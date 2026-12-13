from pathlib import Path
import contextlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, 'path', [str(ROOT / 'assets/install'), *sys.path]):
    import health
    import nginx_limits


class ForkRuntime(unittest.TestCase):
    def test_nginx_limits(self):
        source = "# worker_connections 128;\nevents {\n\tworker_connections 768; # foo\n}\n"
        result = nginx_limits.configure(source)
        self.assertIn('worker_connections 8192; # foo', result)
        self.assertIn('worker_rlimit_nofile 65535;', result)
        self.assertIn('# worker_connections 128;', result)
        self.assertEqual(nginx_limits.configure(result), result)
        with self.assertRaises(ValueError):
            nginx_limits.configure(source + source)

    def test_stability(self):
        with patch.object(health.time, 'sleep') as sleep, patch.object(health, 'snapshot') as read:
            read.return_value = {'Xray': '10'}
            self.assertEqual(health.stable('bin'), read.return_value)
            self.assertEqual(sum(call.args[0] for call in sleep.call_args_list), 30)
            read.side_effect = [{'Xray': '10'}, {'Xray': '11'}]
            with self.assertRaisesRegex(RuntimeError, 'Xray'):
                health.stable('bin')
        for state, restarts in [('active', 2), ('activating', 0), ('failed', 0)]:
            raw = f'ActiveState={state}\nMainPID=1\nNRestarts={restarts}\nInvocationID=test'
            with patch.object(health, 'run', return_value=raw), self.assertRaises(RuntimeError):
                health.snapshot('bin')

    def test_final_checks(self):
        state = {unit: ('123', 'id') for unit in health.SERVICES}
        state['Xray'] = '321'
        args = ['example.org', '1111', '2222', '3333', '4444', '5555', '6666',
                '7777', '8888', '9999', 'bin']
        for failure in ('', 'http', 'port', 'dns', 'tls'):
            def command(tool, *options, data=None):
                self.assertNotIn('/private/', ' '.join(options))
                if tool == 'ss':
                    if failure == 'port':
                        return ''
                    return '/dev/shm/uds2023.sock pid=321, pid=123,'
                if tool == 'dig':
                    return '0.0.0.0' if failure == 'dns' else '1.1.1.1'
                if tool == 'curl':
                    self.assertNotIn('-k', options)
                    if failure == 'tls':
                        raise subprocess.CalledProcessError(60, '/private/')
                    return '502' if failure == 'http' else '200'
                return ''

            out = io.StringIO()
            with (patch.object(health, 'snapshot', return_value=state),
                  patch.object(health, 'xray_config', return_value=True),
                  patch.object(health.time, 'sleep'),
                  patch.object(health, 'run', side_effect=command),
                  patch.object(sys, 'stdin', io.StringIO('/private/\n')),
                  contextlib.redirect_stdout(out)):
                self.assertEqual(health.main(*args), int(bool(failure)))
            self.assertNotIn('/private/', out.getvalue())

    def test_generated_xray_config(self):
        config = {
            'dns': {'queryStrategy': 'UseIPv4', 'servers': [
                {'address': '127.0.0.1', 'port': 57998, 'queryStrategy': 'UseIPv4'}]},
            'inbounds': [{'listen': '127.0.0.1', 'port': 12345, 'streamSettings': {
                'network': 'ws', 'sockopt': {'trustedXForwardedFor': ['X-Forwarded-For']}}}],
        }
        with patch.object(Path, 'read_text', return_value=json.dumps(config)):
            self.assertTrue(health.xray_config('xray', '12345', '57998'))
            self.assertFalse(health.xray_config('xray', '12345', '53'))
        config['inbounds'][0]['listen'] = '0.0.0.0'
        with patch.object(Path, 'read_text', return_value=json.dumps(config)):
            self.assertFalse(health.xray_config('xray', '12345', '57998'))

    def test_telemt_render(self):
        text = (ROOT / 'assets/telemt/telemt.toml.template').read_text()
        for field, value in {'TG_USER': 'fixture', 'TG_SECRET': 'ab' * 16,
                             'TG_PORT': '18080', 'TG_DECOY_PORT': '18082',
                             'TG_PATH_NO_SLASH': 'test', 'DOMAIN': 'example.org',
                             'SERVER_IP': '192.0.2.1'}.items():
            text = text.replace('__' + field + '__', value)
        config = tomllib.loads(text)
        self.assertEqual(config['server']['listeners'][0]['port'], 18080)
        self.assertEqual(config['web']['carrier'], 'https')

    def test_installer_gate(self):
        script = (ROOT / 'install.sh').read_text()
        self.assertIn('\ninstall/health.py\n', script)
        self.assertIn('\ninstall/nginx_limits.py\n', script)
        self.assertLess(script.index('health_ok=no'), script.index('[[ "$health_ok" == yes ]] || fail'))
        self.assertLess(script.index('[[ "$health_ok" == yes ]] || fail'),
                        script.index('Установка завершена, службы прошли проверку.'))

    def test_ws_profiles(self):
        source = (ROOT / 'install.sh').read_text()
        start = source.index('    \'{\n      "network": "ws"')
        stream = json.loads(source[start:].split("'")[1])
        self.assertEqual(stream['sockopt']['trustedXForwardedFor'], ['X-Forwarded-For'])
        result = subprocess.check_output(['bash', '-ec', """
            source assets/nginx/vless-profiles.sh
            DOMAIN=example.org
            for i in 1 2 3 4 5 6; do
                VLESS_EXTRA_NAMES+=("test$i")
                VLESS_EXTRA_TRANSPORTS+=(ws)
                VLESS_EXTRA_PATHS+=("/test$i")
                VLESS_EXTRA_PORTS+=("1234$i")
            done
            render_additional_vless_sql
            render_additional_vless_locations assets/nginx/vhost.conf.template
        """], cwd=ROOT, text=True)
        self.assertEqual(result.count('"trustedXForwardedFor":["X-Forwarded-For"]'), 6)
        self.assertEqual(result.count('X-Forwarded-For $remote_addr;'), 6)
        self.assertNotIn('$proxy_add_x_forwarded_for', result)

    def test_dns_repeat(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fixture.db'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE settings(key TEXT, value TEXT)')
                for _ in range(2):
                    subprocess.run([sys.executable, ROOT / 'assets/adguard/configure_xui_dns.py',
                                    path, '57998'], check=True, capture_output=True)
                    config = json.loads(db.execute('SELECT value FROM settings').fetchone()[0])
                    self.assertEqual(config['dns']['queryStrategy'], 'UseIPv4')
                    self.assertEqual(config['dns']['servers'][0]['queryStrategy'], 'UseIPv4')

    def test_panel_jwt(self):
        code = (ROOT / 'install.sh').read_text().split('printf \'%s\' "$TG_PANEL_HASH" | python3 -c \'')[1]
        code = code.split("\n' \"$WORKDIR/telemt-panel.toml.template\"")[0]
        keys = set()
        for _ in range(2):
            output = subprocess.check_output([sys.executable, '-c', code,
                                              ROOT / 'assets/telemt/telemt-panel.toml.template',
                                              '8080'], input='fixture', text=True)
            auth = tomllib.loads(output)['auth']
            self.assertEqual(auth['password_hash'], 'fixture')
            self.assertRegex(auth['jwt_secret'], '^[0-9a-f]{64}$')
            keys.add(auth['jwt_secret'])
        self.assertEqual(len(keys), 2)

    def test_firewall_preserves_existing_rules_and_allows_ssh_before_deny(self):
        installer = (ROOT / 'install.sh').read_text()
        firewall = installer[installer.index('ufw_status='):]
        self.assertNotIn('ufw --force reset', firewall)
        self.assertLess(firewall.index('ufw allow "${SSH_PORT}/tcp"'),
                        firewall.index('ufw default deny incoming'))

    def test_stealth_and_ipv6_disabled(self):
        installer = (ROOT / 'install.sh').read_text()
        self.assertIn('net.ipv6.conf.all.disable_ipv6 = 1', installer)
        self.assertIn('net.ipv6.conf.default.disable_ipv6 = 1', installer)
        self.assertIn('net.ipv6.conf.lo.disable_ipv6 = 1', installer)
        self.assertIn('net.ipv4.icmp_echo_ignore_all = 1', installer)
        self.assertIn("sed -i 's/^IPV6=.*/IPV6=no/' /etc/default/ufw", installer)
        self.assertNotIn("grep -qx 'IPV6=yes' /etc/default/ufw", installer)

    def test_credentials_stay_private_without_terminal_dump(self):
        installer = (ROOT / 'install.sh').read_text()
        self.assertNotIn('cat /root/server_credentials.txt', installer)
        self.assertNotRegex(installer, r'chmod 644 .*privkey\.pem')
        self.assertNotIn('chmod 755 /root ', installer)

    def test_panel_has_dedicated_https_port_outside_public_nginx(self):
        template = (ROOT / 'assets/nginx/vhost.conf.template').read_text()
        installer = (ROOT / 'install.sh').read_text()
        self.assertNotIn('__PANEL_', template)
        self.assertIn("('webListen', '0.0.0.0')", installer)
        self.assertIn("('webPort', '${PANEL_PORT}')", installer)
        self.assertIn("('webCertFile',", installer)
        self.assertIn("('webKeyFile',", installer)
        self.assertIn('https://${DOMAIN}:${PANEL_PORT}${PANEL_PATH}', installer)
        self.assertNotRegex(installer, r'ufw allow [^\n]*PANEL_PORT')

    def test_subscription_upstreams_use_verified_tls(self):
        template = (ROOT / 'assets/nginx/vhost.conf.template').read_text()
        self.assertEqual(template.count('proxy_pass https://127.0.0.1:__SUB_PORT__;'), 3)
        self.assertNotIn('proxy_pass http://127.0.0.1:__SUB_PORT__;', template)
        self.assertIn('proxy_ssl_server_name on;', template)
        self.assertIn('proxy_ssl_name __DOMAIN__;', template)
        self.assertIn('proxy_ssl_verify on;', template)
        self.assertIn('proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;', template)

    def test_apple_subscription_template_installed_and_configured_by_default(self):
        installer = (ROOT / 'install.sh').read_text()
        self.assertIn('sub-template/index.html', installer)
        self.assertIn('/etc/x-ui/sub_templates/apple', installer)
        self.assertIn("('subThemeDir', '/etc/x-ui/sub_templates/apple')", installer)
        self.assertIn("'subThemeDir'", installer)

    def test_zero_bloat_disk_optimization(self):
        installer = (ROOT / 'install.sh').read_text()
        self.assertIn('optimize_disk_footprint', installer)
        self.assertIn('apt-get clean', installer)
        self.assertIn('/var/cache/apt/archives/*', installer)
        self.assertIn('/var/lib/apt/lists/*', installer)
        self.assertIn('rm -f /usr/local/x-ui/bin/*_IR.dat', installer)
        self.assertNotIn('python3-pip', installer)
        self.assertNotIn('git ca-certificates', installer)

