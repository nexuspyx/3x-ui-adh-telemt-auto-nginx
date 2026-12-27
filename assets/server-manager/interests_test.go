package main

import (
	"fmt"
	"os"
	"testing"
	"time"
)

func TestActivity(t *testing.T) {
	catalog = map[string]bool{"example.com": true}
	b := batch{}
	ids := identities{identity("test"): "key"}
	line := "2026/12/27 10:01:00 from tcp:local accepted tcp:www.example.com:443 [in -> out] email: test\n"
	path := t.TempDir() + "/access"
	write := func(s string) {
		if err := os.WriteFile(path, []byte(s), 0600); err != nil {
			t.Fatal(err)
		}
	}
	write(line)
	c := cursor{}
	read := func() {
		if err := c.read(path, b, ids); err != nil {
			t.Fatal(err)
		}
	}
	read()
	if len(b) != 0 {
		t.Fatal("backfill")
	}
	write(line + line + line)
	read()
	if b["key"].Sites["example.com"].N != 1 || b["key"].Domains != 2 {
		t.Fatal(b)
	}
	write("2026/12/27 10:25:00 from x accepted udp:192.0.2.1:443 [x] email: test\n")
	read()
	if b["key"].IPs != 1 {
		t.Fatal("truncate")
	}
	write("2026/12/27 10:25:00 from x accepted udp:192.0.2.1:443 [x] email: test\n" + line)
	if err := os.Rename(path, path+".1"); err != nil {
		t.Fatal(err)
	}
	write(line)
	read()
	read()
	c.file.Close()
	if b["key"].Domains != 4 {
		t.Fatal("rotation")
	}
	db, err := openStore(":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	now := time.Now().UTC()
	for _, age := range []int{-29, -30} {
		if err = b.save(db, now.AddDate(0, 0, age).Format(dayLayout)); err != nil {
			t.Fatal(err)
		}
	}
	if err = expire(db, now); err != nil {
		t.Fatal(err)
	}
	var count int
	if db.QueryRow("SELECT count(*) FROM daily").Scan(&count) != nil || count != 1 {
		t.Fatal(count)
	}
}
func TestScale(t *testing.T) {
	catalog = map[string]bool{}
	for j := 0; j < 64; j++ {
		catalog[fmt.Sprintf("example%d.com", j)] = true
	}
	for _, n := range []int{100, 500, 1000} {
		b := batch{}
		ids := identities{}
		start := time.Now()
		for i := 0; i < n; i++ {
			email := fmt.Sprint(i)
			ids[identity(email)] = fmt.Sprintf("%064d", i)
			for j := 0; j < 100; j++ {
				b.add(fmt.Sprintf("2026/12/27 10:01:00 from x accepted tcp:example%d.com:443 [x] email: %d", j%64, i), ids)
			}
		}
		path := t.TempDir() + "/db"
		db, err := openStore(path)
		if err != nil {
			t.Fatal(err)
		}
		for i := 0; i < 30; i++ {
			if err = b.save(db, time.Now().AddDate(0, 0, -i).Format(dayLayout)); err != nil {
				t.Fatal(n, i, err)
			}
		}
		db.Close()
		info, _ := os.Stat(path)
		t.Log(n, info.Size(), time.Since(start))
	}
}

func TestCatalog(t *testing.T) {
	var err error
	catalog, err = readCatalog("interests-catalog.json")
	if err != nil {
		t.Fatal(err)
	}
	b := batch{}
	for _, d := range []string{"www.ozon.ru", "unknown.example.com", "ozon.ru.example.com", "ozon.ru"} {
		b.add("2026/12/27 10:01:00 from x accepted tcp:"+d+":443 [x] email: test", identities{identity("test"): "k"})
	}
	s := b["k"]
	if len(s.Sites) != 1 || s.Sites["ozon.ru"].N != 1 || s.Other != 2 {
		t.Fatal(s)
	}
}
