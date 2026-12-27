package main

import (
	"bufio"
	"bytes"
	"compress/zlib"
	"crypto/sha256"

	"database/sql"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"os/signal"
	"regexp"
	"strings"
	"syscall"
	"time"

	"golang.org/x/net/publicsuffix"
	_ "modernc.org/sqlite"
)

const database = "/var/lib/server-manager/interests/interests.db"
const access = "/var/log/x-ui/access.log"
const dayLayout = "2006-01-02"

type entry struct{ N, Last int }
type summary struct {
	Domains, IPs, Other int
	Sites               map[string]entry
}
type batch map[string]*summary

var valid = regexp.MustCompile("^[a-z0-9-]+([.][a-z0-9-]+)+$")
var skip = regexp.MustCompile("(^|[.])(doubleclick.net|cloudfront.net|akamaiedge.net|google-analytics.com|googlesyndication.com|googletagmanager.com|windowsupdate.com|push.apple.com|captive.apple.com|connectivitycheck.gstatic.com|gstatic.com|icloud.com|app-measurement.com|googleapis.com|cloudflare-dns.com|dns.google)$")

func site(h string) string {
	h = strings.ToLower(strings.TrimSuffix(h, "."))
	if len(h) > 253 || !valid.MatchString(h) || skip.MatchString(h) {
		return ""
	}
	_, icann := publicsuffix.PublicSuffix(h)
	if !icann {
		return ""
	}
	d, err := publicsuffix.EffectiveTLDPlusOne(h)
	if err != nil || len(d) > 63 {
		return ""
	}
	switch d {
	case "googlevideo.com", "ytimg.com":
		return "youtube.com"
	}
	return d
}

func identity(email string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(email))) }

type identities map[string]string

var catalog map[string]bool

func readCatalog(path string) (map[string]bool, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var groups map[string][]string
	if len(raw) > 16384 || json.Unmarshal(raw, &groups) != nil {
		return nil, fmt.Errorf("catalog")
	}
	names := map[string]bool{}
	for group, domains := range groups {
		if strings.TrimSpace(group) == "" {
			return nil, fmt.Errorf("group")
		}
		for _, d := range domains {
			if d == "" || d != site(d) || names[d] {
				return nil, fmt.Errorf("domain")
			}
			names[d] = true
		}
	}
	if len(names) == 0 || len(names) > 64 {
		return nil, fmt.Errorf("catalog size")
	}
	return names, nil
}

func clients() (identities, error) {
	raw, err := os.ReadFile("/run/sm-interests/clients.json")
	if err != nil {
		return nil, err
	}
	var ids identities
	err = json.Unmarshal(raw, &ids)
	return ids, err
}

func (b batch) add(line string, ids identities) {
	if len(line) < 20 || len(line) > 4096 {
		return
	}
	_, tail, ok := strings.Cut(line, " accepted ")
	if !ok {
		return
	}
	target, tail, ok := strings.Cut(tail, " ")
	if !ok {
		return
	}
	_, email, ok := strings.Cut(tail, "email: ")
	email = strings.TrimSpace(email)
	if !ok || email == "" || len(email) > 256 {
		return
	}
	host, _, err := net.SplitHostPort(strings.TrimPrefix(strings.TrimPrefix(target, "tcp:"), "udp:"))
	if err != nil {
		return
	}
	t, err := time.Parse("2006/01/02 15:04:05", line[:19])
	if err != nil {
		return
	}
	key, known := ids[identity(email)]
	if !known {
		return
	}
	s := b[key]
	if s == nil {
		if len(b) >= 1000 {
			return
		}
		s = &summary{Sites: map[string]entry{}}
		b[key] = s
	}
	if net.ParseIP(host) != nil {
		s.IPs++
		return
	}
	s.Domains++
	d := site(host)
	if !catalog[d] {
		s.Other++
		return
	}
	slot := int(t.Unix() / 600)
	v, exists := s.Sites[d]
	if exists && v.Last >= slot {
		return
	}
	if !exists && len(s.Sites) >= 64 {
		return
	}
	s.Sites[d] = entry{v.N + 1, slot}
}

func openStore(path string) (*sql.DB, error) {
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(1)
	_, err = db.Exec(`PRAGMA busy_timeout=3000; PRAGMA page_size=4096;
 PRAGMA max_page_count=12000; PRAGMA cache_size=-1500;
 PRAGMA journal_mode=DELETE; PRAGMA secure_delete=ON;
 CREATE TABLE IF NOT EXISTS daily(day TEXT,client TEXT,data BLOB,PRIMARY KEY(day,client)) WITHOUT ROWID;`)
	return db, err
}
func expire(db *sql.DB, now time.Time) error {
	_, err := db.Exec("DELETE FROM daily WHERE day < ?", now.UTC().AddDate(0, 0, -29).Format(dayLayout))
	return err
}
func load(db *sql.DB, day string) (batch, error) {
	rows, err := db.Query("SELECT client,data FROM daily WHERE day=?", day)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	b := batch{}
	for rows.Next() {
		var k string
		var data []byte
		var s summary
		if err = rows.Scan(&k, &data); err != nil {
			return nil, err
		}
		reader, e := zlib.NewReader(bytes.NewReader(data))
		if e != nil {
			return nil, e
		}
		e = json.NewDecoder(io.LimitReader(reader, 8192)).Decode(&s)
		reader.Close()
		if e != nil || s.Sites == nil {
			return nil, fmt.Errorf("invalid row")
		}
		b[k] = &s
	}
	return b, rows.Err()
}
func (b batch) save(db *sql.DB, day string) error {
	tx, err := db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	stmt, err := tx.Prepare("INSERT INTO daily VALUES(?,?,?) ON CONFLICT(day,client) DO UPDATE SET data=excluded.data")
	if err != nil {
		return err
	}
	defer stmt.Close()
	var buf bytes.Buffer
	writer := zlib.NewWriter(&buf)
	for k, s := range b {
		raw, err := json.Marshal(s)
		if err != nil {
			return err
		}
		buf.Reset()
		writer.Reset(&buf)
		if _, err = writer.Write(raw); err != nil {
			return err
		}
		if err = writer.Close(); err != nil {
			return err
		}
		if _, err = stmt.Exec(day, k, buf.Bytes()); err != nil {
			return err
		}
	}
	return tx.Commit()
}

type cursor struct {
	file *os.File
	pos  int64
}

func (c *cursor) read(path string, b batch, ids identities) error {
	info, err := os.Stat(path)
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() {
		return fmt.Errorf("invalid log")
	}
	if c.file == nil {
		c.file, err = os.Open(path)
		c.pos = info.Size()
		return err
	}
	old, err := c.file.Stat()
	if err != nil {
		return err
	}
	if old.Size() < c.pos {
		c.pos = 0
	}
	if _, err = c.file.Seek(c.pos, 0); err != nil {
		return err
	}
	r := bufio.NewReaderSize(c.file, 8192)
	for i := 0; i < 2000; i++ {
		line, e := r.ReadSlice('\n')
		if e == io.EOF {
			if !os.SameFile(info, old) {
				next, e := os.Open(path)
				if e != nil {
					return e
				}
				c.file.Close()
				c.file = next
				c.pos = 0
			}
			return nil
		}
		if e != nil && e != bufio.ErrBufferFull {
			return e
		}
		c.pos += int64(len(line))
		if e == nil {
			b.add(string(line), ids)
		}
	}
	return nil
}
func run() error {
	db, err := openStore(database)
	if err != nil {
		return err
	}
	defer db.Close()
	if err = expire(db, time.Now()); err != nil || len(os.Args) > 1 {
		return err
	}
	day := time.Now().UTC().Format(dayLayout)
	b, err := load(db, day)
	if err != nil {
		return err
	}
	catalog, err = readCatalog("/etc/sm-interests/interests-catalog.json")
	if err != nil {
		return err
	}
	ids, err := clients()
	if err != nil {
		return err
	}
	var c cursor
	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGTERM, os.Interrupt)
	tick := time.NewTicker(5 * time.Second)
	flush := time.NewTicker(15 * time.Minute)
	for {
		select {
		case <-stop:
			return b.save(db, day)
		case <-flush.C:
			if updated, e := readCatalog("/etc/sm-interests/interests-catalog.json"); e == nil {
				catalog = updated
			}
			ids, err = clients()
			if err != nil {
				return err
			}
			if err = b.save(db, day); err != nil {
				return err
			}
		case <-tick.C:
			now := time.Now().UTC()
			if next := now.Format(dayLayout); next != day {
				if err = b.save(db, day); err != nil {
					return err
				}
				day = next
				b, err = load(db, day)
				if err != nil {
					return err
				}
			}
			if err = c.read(access, b, ids); err != nil && !os.IsNotExist(err) {
				return err
			}
		}
	}
}
func main() {
	if run() != nil {
		log.Fatal("Сбор статистики остановлен из-за ошибки ввода-вывода")
	}
}
