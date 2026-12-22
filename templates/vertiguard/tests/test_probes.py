"""The root probes, run with bash against fake commands. Linux only: CI runs them, other systems skip them.

The fakes are exported bash functions (BASH_FUNC_<name>%%), which win over any command in PATH. sudo
never passes them on, so they only exist here.
"""

import http.server
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta

PROBES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "probes")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "needs Linux and bash")
@unittest.skipIf(os.path.exists("/etc/vertiguard/probes.conf"), "a real probes.conf would override the test settings")
class ProbesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        for name in ("a", "b"):  # what an unquoted * would turn into, in the folder the probe runs from
            open(os.path.join(self.tmp, name), "w").close()

    def path(self, name):
        return os.path.join(self.tmp, name)

    def fixture(self, name, text):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write(text)
        return self.path(name)

    def run_probe(self, probe, *args, fakes=None, code=0, **settings):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "TMP_DIR": self.tmp, "LOOK_AGAIN": "0", **settings}
        for command, body in (fakes or {}).items():
            env[f"BASH_FUNC_{command}%%"] = "() { " + body + "\n}"
        r = subprocess.run(["bash", os.path.join(PROBES, probe), *args], capture_output=True, text=True,
                           env=env, cwd=self.tmp, timeout=60)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return json.loads(r.stdout)

    # What the real one does, for commands that only exist here as functions.
    TIMEOUT = 'while [[ $1 == -* ]]; do shift; done; shift; "$@"'

    def test_json_str_drops_control_characters(self):
        script = f'. "{PROBES}/lib/common.sh"; json_str "$1"'
        value = 'a\x01b\x7fc\x1b[31m\rd\ne\tf"g\\h ñ'
        r = subprocess.run(["bash", "-c", script, "_", value], capture_output=True, text=True, cwd=self.tmp)
        self.assertEqual(json.loads(r.stdout), 'abc[31md\ne f"g\\h ñ')

    def test_config_lists_are_never_globbed(self):
        log = self.path("systemctl.log")
        fakes = {"systemctl": f'echo "$*" >> "{log}"; return 0'}
        data = self.run_probe("check_services.sh", fakes=fakes, SERVICES="* ?", URLS="")
        self.assertEqual(data["checks"], {"*": "OK", "?": "OK"})

        data = self.run_probe("restart_service.sh", "--list", fakes=fakes, RESTARTABLE="*")
        self.assertEqual(data["restartable"], ["*"])
        data = self.run_probe("restart_service.sh", "a", fakes=fakes, RESTARTABLE="*")
        self.assertFalse(data["ok"])
        with open(log) as f:
            self.assertNotIn("restart", f.read())

    def test_system_never_does_arithmetic_on_unchecked_text(self):
        # $((x * 1024)) with x='BASH_VERSINFO[$(cmd)]' runs cmd (an array that exists, so set -u doesn't stop it).
        pwned = self.path("pwned")
        df = self.fixture("df.txt", "\n".join([
            "1K-blocks Used Use% IUse% Mounted on",
            "100 50 50% 7% /",
            f"BASH_VERSINFO[$(touch {pwned})] 1 1% 1% /evil",
            "1 $(touch " + pwned + ") 1% 1% /evil2",
            f"9 9 1% BASH_VERSINFO[$(touch${{IFS}}{pwned})]% /evil3",
            "10 1 5% 1% /boot",
            "10 1 5% 1% /boot/efi",
            "7 x 5% 1% /bad",
            "8 2 - 1% /dash",
            "200 20 10% - /srv/my data",
        ]) + "\n")
        ps = self.fixture("ps.txt", f"BASH_VERSINFO[$(touch {pwned})] 1.0 evil\n2048 0.5 good proc\n64 $(id) bad cpu\n")
        data = self.run_probe("system.sh", fakes={"df": f'cat "{df}"', "ps": f'cat "{ps}"'})
        self.assertFalse(os.path.exists(pwned))
        self.assertEqual([(d["mount"], d["size"], d["used"], d["pct"], d["inodes_pct"]) for d in data["disks"]],
                         [("/", 102400, 51200, 50, 7), ("/evil3", 9216, 9216, 1, 0),
                          ("/srv/my data", 204800, 20480, 10, 0)])
        self.assertEqual(data["top"], [{"name": "good proc", "rss": 2097152, "cpu": 0.5}])
        self.assertIsInstance(data["cpu_pct"], int)

    def test_memory_and_cpu_without_awk(self):
        # Debian's and Ubuntu's awk stops at 2147483647: the RAM was always at 0% there, and the CPU too after some weeks.
        data = self.run_probe("system.sh", fakes={"awk": "return 1"})
        with open("/proc/meminfo") as f:
            meminfo = {name: int(rest.split()[0]) * 1024 for name, rest in (line.split(":", 1) for line in f)}
        self.assertEqual((data["mem_total"], data["swap_total"]), (meminfo["MemTotal"], meminfo["SwapTotal"]))
        self.assertGreater(data["mem_available"], 0)
        self.assertLess(data["mem_available"], data["mem_total"])
        self.assertIn(data["cpu_pct"], range(101))

    def test_a_probe_that_hangs_stops_on_its_own(self):
        started = time.monotonic()
        data = self.run_probe("check_services.sh", fakes={"systemctl": "return 0", "curl": "sleep 31.7"}, code=1,
                              SERVICES="nginx", URLS="https://example.com", PROBE_LIMIT="1")
        self.assertEqual(data, {"error": "it took more than 1 s"})
        self.assertLess(time.monotonic() - started, 8)
        left = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
        self.assertNotIn("sleep 31.7", left)

    def test_websites_are_asked_at_the_same_time(self):
        curl = 'sleep 1; echo "200 0.1"'
        started = time.monotonic()
        urls = [f"https://{i}.example.com" for i in range(10)]
        data = self.run_probe("check_services.sh", fakes={"systemctl": "return 0", "curl": curl}, URLS=" ".join(urls))
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual(data["checks"], {"nginx": "OK", **{url: "OK" for url in urls}})
        self.assertEqual(data["ms"], {url: 100 for url in urls})

    def test_a_full_disk_does_not_make_the_websites_look_down(self):
        curl = {"mktemp": "return 1", "systemctl": "return 0", "curl": 'echo "200 0.1"'}
        data = self.run_probe("check_services.sh", fakes=curl, URLS="https://example.com", TMPDIR="/none")
        self.assertEqual(data["checks"], {"nginx": "OK", "https://example.com": "OK"})

    def test_not_being_able_to_ask_is_not_a_website_that_is_down(self):
        data = self.run_probe("check_services.sh", fakes={"systemctl": "return 0", "curl": "return 127"}, code=1,
                              URLS="https://example.com")
        self.assertEqual(data, {"error": "could not ask the websites: curl does not run"})

    def test_what_is_set_to_nothing_stays_empty(self):
        fakes = {"systemctl": "return 3", "rclone": 'echo "[]"; echo "$*" > "$TMP_DIR/rclone.args"'}
        self.assertEqual(self.run_probe("check_services.sh", fakes=fakes, SERVICES="", URLS="")["checks"], {})
        self.assertEqual(self.run_probe("backup_watchdog.sh", fakes=fakes, BACKUP_REMOTE="b2:x", BACKUP_PREFIX="")["prefix"], "")
        with open(self.path("rclone.args")) as f:
            self.assertIn("--include *", f.read())

    def test_why_a_website_does_not_answer(self):
        # curl says it with its exit code; the last argument is the URL.
        curl = ('case "${@: -1}" in *dns*) echo "000 0"; return 6 ;; *refused*) echo "000 0"; return 7 ;; '
                '*slow*) echo "000 10.0"; return 28 ;; *cert*) echo "000 0"; return 60 ;; *empty*) return 52 ;; '
                '*500*) echo "500 0.2" ;; *moved*) echo "301 0.2" ;; esac')
        hosts = ("dns", "refused", "slow", "cert", "empty", "500", "moved")
        data = self.run_probe("check_services.sh", fakes={"systemctl": "return 0", "curl": curl},
                              URLS=" ".join(f"https://{h}.example.com" for h in hosts))
        self.assertEqual([data["checks"][f"https://{h}.example.com"] for h in hosts],
                         ["FAIL(dns)", "FAIL(refused)", "FAIL(timeout)", "FAIL(tls)", "FAIL(000)", "FAIL(500)", "OK"])

    def test_what_fails_gets_a_second_look(self):
        # Every command fails the first time only, as during a restart.
        once = 'm="$TMP_DIR/seen-$(tr -c a-z0-9 - <<<"%s")"; if [ -e "$m" ]; then %s; else touch "$m"; %s; fi'
        fakes = {"systemctl": 'case "$1" in is-active) ' + once % ("$*", "return 0", "return 3") + " ;; esac",
                 "docker": '[ "$1" = ps ] && return; ' + once % ("$*", "echo running", "echo restarting"),
                 "timeout": self.TIMEOUT,
                 "curl": once % ("${@: -1}", 'echo "200 0.1"', 'echo "502 0.1"')}
        data = self.run_probe("check_services.sh", fakes=fakes, SERVICES="nginx mariadb", CONTAINERS="web",
                              URLS="https://example.com")
        self.assertEqual(data["checks"], {"nginx": "OK", "mariadb": "OK", "container:web": "OK", "https://example.com": "OK"})

    def test_containers(self):
        docker = ('case "$*" in "ps -q") return 0 ;; *" -- good") echo "running healthy" ;; *" -- plain") echo running ;; '
                  '*" -- sick") echo "running unhealthy" ;; *" -- off") echo exited ;; *) return 1 ;; esac')
        fakes = {"systemctl": "return 0", "docker": docker, "timeout": self.TIMEOUT}
        data = self.run_probe("check_services.sh", fakes=fakes, SERVICES="nginx", CONTAINERS="good plain sick off nope")
        self.assertEqual({k.replace("container:", ""): v for k, v in data["checks"].items()},
                         {"nginx": "OK", "good": "OK", "plain": "OK", "sick": "FAIL(unhealthy)", "off": "FAIL(exited)",
                          "nope": "FAIL(missing)"})
        fakes["docker"] = "return 1"
        data = self.run_probe("check_services.sh", fakes=fakes, SERVICES="nginx", CONTAINERS="good")
        self.assertEqual(data["checks"]["container:good"], "FAIL(docker)")

    def test_a_docker_that_hangs_does_not_hide_the_rest(self):
        for hangs in ("docker", "*inspect*"):  # all of it, or only what is about the containers
            timeout = f'case "$2 $*" in {hangs}*) return 124 ;; esac; {self.TIMEOUT}'
            fakes = {"systemctl": '[ "$4" != mariadb ]', "docker": "return 0", "timeout": timeout, "curl": 'echo "200 0.1"'}
            data = self.run_probe("check_services.sh", fakes=fakes, SERVICES="nginx mariadb", CONTAINERS="web db",
                                  URLS="https://example.com")
            self.assertEqual(data["checks"], {"nginx": "OK", "mariadb": "FAIL", "container:web": "FAIL(docker)",
                                              "container:db": "FAIL(docker)", "https://example.com": "OK"}, hangs)

    def test_docker_that_is_down_is_an_error(self):
        dead = {"docker": "return 1", "systemctl": "return 0", "timeout": self.TIMEOUT}  # enabled, but not answering
        self.assertEqual(self.run_probe("docker_status.sh", fakes=dead, code=1), {"error": "Docker does not answer"})
        off = {**dead, "systemctl": "return 1"}  # installed and switched off
        self.assertFalse(self.run_probe("docker_status.sh", fakes=off)["configured"])

    def test_podman_that_may_not_see_its_containers(self):
        fakes = {"docker": 'case "$*" in --version) echo "podman version 5.8.2" ;; version) echo "Version: 5.8.2" ;; '
                           '*) echo "cannot set user namespace" >&2; return 125 ;; esac',
                 "systemctl": '[ "$1" = is-active ]', "timeout": self.TIMEOUT}
        data = self.run_probe("docker_status.sh", fakes=fakes, code=1)
        self.assertEqual(data, {"error": "Podman can't get to its containers from the service, the README says how to "
                                         "let it: cannot set user namespace"})
        data = self.run_probe("check_services.sh", fakes=fakes, SERVICES="", CONTAINERS="web")
        self.assertEqual(data["checks"], {"container:web": "FAIL(docker)"})  # and not "missing"

    def test_docker_restart_policies(self):
        docker = ("case \"$*\" in info) ;; 'ps -aq') echo a1; echo b2 ;; inspect*) echo '/web always'; echo '/job no' ;; "
                  "ps*) echo '{\"Names\":\"web\"}'; echo '{\"Names\":\"job\"}' ;; stats*) echo '{\"Name\":\"web\"}' ;; esac")
        data = self.run_probe("docker_status.sh", fakes={"docker": docker, "timeout": self.TIMEOUT})
        self.assertEqual(data["restart"], {"web": "always", "job": "no"})
        self.assertEqual([c["Names"] for c in data["containers"]], ["web", "job"])

    STATUS = ("printf 'Status for the jail: %s\\n|- Filter\\n|  |- Currently failed:\\t1\\n|  |- Total failed:\\t08\\n"
              "|- Actions\\n   |- Currently banned:\\t%s\\n   |- Total banned:\\t%s\\n   `- Banned IP list:\\t%s\\n'")

    def fail2ban(self, log):
        return ('case "$*" in ping) echo "Server replied: pong" ;; "get logtarget") echo "\\`- ' + log + '" ;; '
                '"status sshd") ' + self.STATUS + ' sshd 2 20 "192.0.2.7 198.51.100.9" ;; '
                '"status web") ' + self.STATUS + ' web 1 5 192.0.2.7 ;; '
                '"set web unbanip 192.0.2.7") echo 1 ;; *) echo "UnknownJail"; return 255 ;; esac')

    def test_fail2ban_adds_up_the_jails(self):
        now, before = datetime.now(), datetime.now() - timedelta(days=2)
        stamp = "%Y-%m-%d %H:%M:%S,123 fail2ban.actions [9]: NOTICE  "
        log = self.fixture("fail2ban.log", "\n".join([
            before.strftime(stamp) + "[sshd] Ban 192.0.2.1", now.strftime(stamp) + "[sshd] Ban 192.0.2.7",
            now.strftime(stamp) + "[sshd] Restore Ban 192.0.2.8", now.strftime(stamp) + "[web] Ban 192.0.2.7",
            now.strftime(stamp) + "[other] Ban 192.0.2.9"]) + "\n")
        data = self.run_probe("fail2ban_report.sh", fakes={"fail2ban-client": self.fail2ban(log)}, JAIL="sshd web")
        self.assertEqual((data["jail"], data["cur_banned"], data["tot_banned"], data["bans_24h"], data["tot_failed"]),
                         ("sshd, web", 3, 25, 2, 16))
        self.assertEqual(data["banned_ips"], "192.0.2.7 198.51.100.9")
        self.assertEqual([(j["name"], j["cur_banned"], j["bans_24h"]) for j in data["jails"]], [("sshd", 2, 1), ("web", 1, 1)])
        data = self.run_probe("fail2ban_report.sh", fakes={"fail2ban-client": self.fail2ban(log)}, JAIL="sshd nope", code=1)
        self.assertEqual(data, {"error": "fail2ban has no jail called nope"})

    def test_fail2ban_on_the_day_its_log_is_rotated(self):
        now, before = datetime.now(), datetime.now() - timedelta(days=2)
        line = "%Y-%m-%d %H:%M:%S,123 fail2ban.actions [9]: NOTICE  [sshd] Ban 192.0.2."
        for name in ("fail2ban.log.1", "fail2ban.log-20261030"):  # Debian's, and the RHEL family's
            log = self.fixture("fail2ban.log", now.strftime(line) + "1\n")
            rotated = self.fixture(name, before.strftime(line) + "2\n" + now.strftime(line) + "3\n")
            older = self.fixture("fail2ban.log-20261023", now.strftime(line) + "4\n")  # not touched for a week
            os.utime(older, (before.timestamp(), before.timestamp()))
            data = self.run_probe("fail2ban_report.sh", fakes={"fail2ban-client": self.fail2ban(log)}, JAIL="sshd")
            self.assertEqual(data["bans_24h"], 2, name)
            os.remove(rotated)

    def test_fail2ban_with_its_log_behind_links(self):
        """/var/log on another disk, and the log too."""
        os.mkdir(self.path("disk"))
        line = datetime.now().strftime("%Y-%m-%d %H:%M:%S,123 fail2ban.actions [9]: NOTICE  [sshd] Ban 192.0.2.1\n")
        os.symlink(self.fixture("real.log", line), self.path("disk/fail2ban.log"))
        os.symlink(self.path("disk"), self.path("log"))
        fakes = {"fail2ban-client": self.fail2ban(self.path("log/fail2ban.log"))}
        self.assertEqual(self.run_probe("fail2ban_report.sh", fakes=fakes, JAIL="sshd")["bans_24h"], 1)

    def test_fail2ban_that_is_stopped_is_an_error(self):
        data = self.run_probe("fail2ban_report.sh", fakes={"fail2ban-client": "return 255"}, code=1)
        self.assertEqual(data, {"error": "fail2ban is not running"})

    def test_unban_from_every_jail(self):
        fakes = {"fail2ban-client": self.fail2ban("/none")}
        self.assertTrue(self.run_probe("unban_ip.sh", "192.0.2.7", fakes=fakes, JAIL="sshd web")["ok"])
        self.assertFalse(self.run_probe("unban_ip.sh", "192.0.2.7", fakes=fakes, JAIL="sshd")["ok"])
        self.assertFalse(self.run_probe("unban_ip.sh", "192.0.2.4; id", fakes=fakes, JAIL="sshd web")["ok"])

    DNF = """
curl-minimal.x86_64                      7.76.1-44.el9_9.1                baseos
NetworkManager.x86_64                    1:1.54.0-3.el9_9                 baseos
Security: kernel-core-5.14.0-2.el9.x86_64 is an installed security update
Obsoleting Packages
new-tool.noarch                          2.0-1.el9                        appstream
    old-tool.noarch                      1.0-1.el9                        @appstream
"""

    def test_dnf_updates(self):
        out = self.fixture("dnf.txt", self.DNF)
        dnf = f'case "$*" in *needs-restarting*) return 0 ;; *--security) sed -n 2p "{out}"; return 100 ;; *) cat "{out}"; return 100 ;; esac'
        data = self.run_probe("updates_check.sh", fakes={"dnf": dnf})
        self.assertEqual((data["manager"], data["updates"], data["security"]), ("dnf", 2, 1))
        self.assertEqual(data["packages"], ["NetworkManager", "curl-minimal"])
        data = self.run_probe("updates_check.sh", fakes={"dnf": "return 0"})
        self.assertEqual((data["updates"], data["security"], data["fresh"]), (0, 0, True))

    def test_dnf_that_cannot_check_is_not_up_to_date(self):
        data = self.run_probe("updates_check.sh", fakes={"dnf": "return 1"}, code=1)
        self.assertEqual(data, {"error": "dnf could not check for updates"})

    @unittest.skipIf(shutil.which("dnf"), "dnf wins over apt")
    def test_apt_updates(self):
        apt = ("echo 'Listing...'; echo 'curl/stable-security 7.88.1-10+deb12u12 amd64 [upgradable from: 7.88.1-10]'; "
               "echo 'nano/stable 7.2-1+deb12u1 amd64 [upgradable from: 7.2-1]'")
        data = self.run_probe("updates_check.sh", fakes={"apt-get": "return 0", "apt": apt})
        self.assertEqual((data["manager"], data["fresh"], data["updates"], data["security"], data["packages"]),
                         ("apt", True, 2, 1, ["curl", "nano"]))
        data = self.run_probe("updates_check.sh", fakes={"apt-get": "return 100", "apt": "echo 'Listing...'"})
        self.assertEqual((data["fresh"], data["updates"]), (False, 0))

    def certificate(self, path, days, name="x"):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        key = self.path("key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", path,
                        "-days", str(days), "-subj", f"/CN={name}"], check=True, capture_output=True)
        return path, key

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_certificates(self):
        live, archive = self.path("le/live"), self.path("le/archive")
        old, key = self.certificate(os.path.join(archive, "localhost", "cert1.pem"), 10)
        # The website still serves the old one, renewed on disk but never reloaded.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(old, key)
        server = http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.certificate(os.path.join(live, "localhost", "fullchain.pem"), 90)
        os.makedirs(os.path.join(live, "broken"))
        with open(os.path.join(live, "broken", "fullchain.pem"), "w") as f:
            f.write("not a certificate")
        port = server.server_address[1]
        urls = f"https://localhost:{port}/x https://127.0.0.1:{port} https://127.0.0.2:1 http://plain.example.com"
        data = self.run_probe("ssl_check.sh", LE_LIVE=live, URLS=urls, fakes={"mktemp": "return 1"})
        self.assertEqual(data["unanswered"], ["127.0.0.2"])
        certs = {c["name"]: c for c in data["certs"]}
        self.assertEqual(set(certs), {"localhost", "broken", "127.0.0.1"})
        self.assertTrue(certs["broken"]["unreadable"])
        self.assertLess(certs["broken"]["days"], 0)
        self.assertIn(certs["localhost"]["days"], (9, 10))
        self.assertTrue(certs["localhost"]["not_reloaded"])
        self.assertIn(certs["127.0.0.1"]["days"], (9, 10))  # not in LE_LIVE: only what it serves
        self.assertNotIn("not_reloaded", certs["127.0.0.1"])

    def test_ssh_logins_only_from_the_ssh_unit_and_anchored(self):
        args = self.path("journalctl.args")
        journal = self.fixture("journal.txt", "\n".join([
            "2026-10-30T15:44:01+0100 host sshd[123]: Accepted publickey for root from 192.0.2.1 port 5555 ssh2",
            "2026-10-30T15:45:01+0100 host sshd[124]: Invalid user x Accepted publickey for root from 203.0.113.9 "
            "port 1 ssh2 from 198.51.100.7 port 2",
            "2026-10-30T15:46:01+0100 host sshd[125]: Failed password for invalid user y from 198.51.100.7 port 3 ssh2",
            "2026-10-30T15:47:01+01:00 host sshd-session[126]: Accepted keyboard-interactive/pam for ana from "
            "2001:db8::1 port 4 ssh2",
        ]) + "\n")
        data = self.run_probe("ssh_logins.sh", fakes={"journalctl": f'echo "$*" > "{args}"; cat "{journal}"'})
        self.assertEqual((data["accepted"], data["failed"]), (2, 2))
        self.assertEqual([(x["user"], x["ip"], x["method"], x["time"][11:16]) for x in data["last"]],
                         [("root", "192.0.2.1", "publickey", "15:44"),
                          ("ana", "2001:db8::1", "keyboard-interactive/pam", "15:47")])
        with open(args) as f:
            used = f.read()
        self.assertIn("_SYSTEMD_UNIT=sshd.service", used)
        self.assertNotIn("_COMM", used)


if __name__ == "__main__":
    unittest.main()
