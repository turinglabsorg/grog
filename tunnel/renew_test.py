#!/usr/bin/env python3
"""Verify renew.sh installs the certificate lego writes for the relay domain and sites. No network."""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

RENEW_SH = Path(__file__).resolve().parent / "renew.sh"


def write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class RenewScriptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.bin_dir = self.home / ".local" / "bin"
        self.lego_dir = self.home / ".config" / "grog-relay" / "lego"
        self.certs_dir = self.lego_dir / "certificates"
        self.sites_file = self.home / ".config" / "grog-relay" / "sites"
        self.remote_root = self.root / "remote"
        self.reloads_log = self.root / "reloads.log"
        self.lego_log = self.root / "lego.log"
        self.fail_domains = self.root / "fail_domains"

        for d in (self.bin_dir, self.certs_dir, self.remote_root / "etc" / "grog-relay"):
            d.mkdir(parents=True, exist_ok=True)

        self.write_stubs()

    def tearDown(self):
        self.tmp.cleanup()

    def write_stubs(self):
        write_executable(
            self.bin_dir / "hush",
            """#!/bin/sh
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--" ]; then
    shift
    exec "$@"
  fi
  shift
done
exit 1
""",
        )

        write_executable(
            self.bin_dir / "lego",
            f"""#!/usr/bin/env python3
import os, pathlib, sys

args = sys.argv[1:]
domains = []
path = None
dns = None
i = 0
while i < len(args):
    if args[i] == "-d":
        domains.append(args[i + 1])
        i += 2
    elif args[i] == "--path":
        path = pathlib.Path(args[i + 1])
        i += 2
    elif args[i] == "--dns":
        dns = args[i + 1]
        i += 2
    else:
        i += 1

first = domains[0]
with open({str(self.lego_log)!r}, "a", encoding="utf-8") as f:
    f.write(f"{{dns}} {{','.join(domains)}}\\n")

fail_file = pathlib.Path({str(self.fail_domains)!r})
if fail_file.exists() and first in fail_file.read_text(encoding="utf-8").splitlines():
    sys.stderr.write(f"simulated lego failure for {{first}}\\n")
    sys.exit(1)

cert_dir = path / "certificates"
cert_dir.mkdir(parents=True, exist_ok=True)
# lego names output files after the first -d flag (replacing * with _).
stem = first.replace("*", "_")
(cert_dir / f"{{stem}}.crt").write_text(f"NEW-CERT-{{first}}\\n", encoding="utf-8")
(cert_dir / f"{{stem}}.key").write_text(f"NEW-KEY-{{first}}\\n", encoding="utf-8")
""",
        )

        write_executable(
            self.bin_dir / "ssh",
            f"""#!/usr/bin/env python3
import hashlib, pathlib, shlex, shutil, sys

remote_root = pathlib.Path({str(self.remote_root)!r})
reloads_log = pathlib.Path({str(self.reloads_log)!r})
args = sys.argv[1:]
cmd = args[-1]

def map_path(p: str) -> pathlib.Path:
    return remote_root / p.lstrip("/")

if cmd.startswith("sha256sum "):
    target = map_path(shlex.split(cmd)[1])
    if target.exists():
        print(hashlib.sha256(target.read_bytes()).hexdigest())
    sys.exit(0)

if cmd.startswith("install -d "):
    target = map_path(shlex.split(cmd)[-1])
    target.mkdir(parents=True, exist_ok=True)
    sys.exit(0)

if "cat > " in cmd:
    dest = cmd.split("cat > ", 1)[1].strip()
    target = map_path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(sys.stdin.buffer.read())
    sys.exit(0)

if cmd.startswith("cd ") and "mv fullchain.pem.new fullchain.pem" in cmd:
    folder = cmd.split()[1]
    base = map_path(folder)
    shutil.move(str(base / "fullchain.pem.new"), str(base / "fullchain.pem"))
    shutil.move(str(base / "privkey.pem.new"), str(base / "privkey.pem"))
    sys.exit(0)

if cmd == "systemctl reload grog-relay":
    with open(reloads_log, "a", encoding="utf-8") as f:
        f.write("reloaded\\n")
    sys.exit(0)

sys.stderr.write(f"unexpected ssh command: {{cmd}}\\n")
sys.exit(2)
""",
        )

    def run_renew(self):
        env = {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GROG_RELAY_DOMAIN": "grooooog.space",
            "GROG_RELAY_SSH": "root@relay.test",
            "GROG_RELAY_LEGO_DIR": str(self.lego_dir),
            "GROG_RELAY_SITES_FILE": str(self.sites_file),
        }
        return subprocess.run(
            ["/bin/sh", str(RENEW_SH)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_installs_apex_named_relay_cert_even_with_stale_wildcard_file(self):
        # Reproduce the Dec 2026 failure: an expired _.grooooog.space.crt matches the
        # relay while lego writes the renewed certificate to grooooog.space.crt.
        (self.certs_dir / "_.grooooog.space.crt").write_text("EXPIRED-CERT\n", encoding="utf-8")
        (self.certs_dir / "_.grooooog.space.key").write_text("EXPIRED-KEY\n", encoding="utf-8")
        relay_dir = self.remote_root / "etc" / "grog-relay"
        (relay_dir / "fullchain.pem").write_text("EXPIRED-CERT\n", encoding="utf-8")
        (relay_dir / "privkey.pem").write_text("EXPIRED-KEY\n", encoding="utf-8")
        self.sites_file.write_text("ragusa.buzz cloudflare\n", encoding="utf-8")

        res = self.run_renew()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("installed on root@relay.test: grooooog.space ragusa.buzz", res.stdout)
        self.assertEqual((relay_dir / "fullchain.pem").read_text(encoding="utf-8"), "NEW-CERT-grooooog.space\n")
        self.assertEqual((relay_dir / "privkey.pem").read_text(encoding="utf-8"), "NEW-KEY-grooooog.space\n")
        self.assertEqual(
            (relay_dir / "domains" / "ragusa.buzz" / "fullchain.pem").read_text(encoding="utf-8"),
            "NEW-CERT-ragusa.buzz\n",
        )
        self.assertEqual(self.reloads_log.read_text(encoding="utf-8").splitlines(), ["reloaded"])

        # Second run with identical certificates must be a no-op without reloading.
        res2 = self.run_renew()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        self.assertIn("relay already has every current certificate", res2.stdout)
        self.assertEqual(self.reloads_log.read_text(encoding="utf-8").splitlines(), ["reloaded"])

    def test_primary_domain_failure_does_not_block_site_renewals(self):
        self.fail_domains.write_text("grooooog.space\n", encoding="utf-8")
        self.sites_file.write_text("ragusa.buzz cloudflare\nfluxkit.dev cloudflare\n", encoding="utf-8")

        res = self.run_renew()
        self.assertEqual(res.returncode, 1)
        self.assertIn("installed on root@relay.test: ragusa.buzz fluxkit.dev", res.stdout)
        self.assertIn("could not renew: grooooog.space", res.stderr)
        self.assertEqual(
            (self.remote_root / "etc" / "grog-relay" / "domains" / "ragusa.buzz" / "fullchain.pem").read_text(
                encoding="utf-8"
            ),
            "NEW-CERT-ragusa.buzz\n",
        )
        self.assertEqual(
            (self.remote_root / "etc" / "grog-relay" / "domains" / "fluxkit.dev" / "fullchain.pem").read_text(
                encoding="utf-8"
            ),
            "NEW-CERT-fluxkit.dev\n",
        )
        self.assertEqual(self.reloads_log.read_text(encoding="utf-8").splitlines(), ["reloaded"])


if __name__ == "__main__":
    unittest.main()
