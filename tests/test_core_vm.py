import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from robotics_harness import core_vm as vm
from robotics_harness.records import HarnessError


class CoreVMTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp) / "private state"
        self.guest = self.root / "guest"
        self.run = self.enterContext(patch.object(vm.subprocess, "run", side_effect=self.command))
        self.socket = self.enterContext(patch.object(vm.socket, "socket"))
        self.sock = self.socket.return_value.__enter__.return_value
        self.sock.getsockname.return_value = ("127.0.0.1", 34567)
        self.enterContext(patch.object(vm, "requirements", return_value=[]))
        self.enterContext(patch.object(vm, "KEYRING", Path(tmp) / "keyring"))
        self.enterContext(patch.object(vm, "DISK", 4096))
        self.usage = self.enterContext(patch.object(vm.shutil, "disk_usage")).return_value
        self.usage.free = 120 * vm.GIB
        self.ram = self.enterContext(patch.object(vm, "_available_ram", return_value=12 * vm.GIB))
        self.running = self.enterContext(patch.object(vm, "_running"))
        self.running.side_effect = lambda *args: self.online
        self.online = False
        self.image = b"cloud image"
        self.checksum = hashlib.sha256(self.image).hexdigest()
        self.signer = vm.PUBLISHER
        self.commands = []

    def command(self, args, cwd=None, **kwargs):
        self.commands.append(args)
        tool, output = args[0], b""
        if tool == "curl":
            self.assertIn("=https", args)
            dest = cwd / args[args.index("--output") + 1]
            if args[-1] == vm.RELEASE + vm.IMAGE:
                self.assertEqual(args[args.index("--max-filesize") + 1], str(2 * vm.GIB))
                if "--continue-at" in args:
                    with dest.open("ab") as stream:
                        stream.write(self.image[dest.stat().st_size:])
                else:
                    dest.write_bytes(self.image)
            elif args[-1].endswith("/SHA256SUMS"):
                dest.write_text(f"{self.checksum} *{vm.IMAGE}\n")
        elif tool == "gpgv":
            output = f"[GNUPG:] VALIDSIG {self.signer} 2026-04-23\n".encode()
        elif tool == "qemu-img":
            self.assertEqual(Path(args[-2]).read_bytes(), self.image)
            Path(args[-1]).write_bytes(b"raw")
        elif tool == "ssh-keygen":
            (cwd / args[-1]).write_text("private-" + args[-1])
            (cwd / (args[-1] + ".pub")).write_text("ssh-ed25519 public-" + args[-1])
        elif tool == "genisoimage":
            self.config = json.loads((cwd / "user-data").read_text().split("\n", 1)[1])
            Path(args[args.index("-output") + 1]).write_bytes(b"seed")
        elif tool == vm.QEMU:
            self.online = True
            self.identity = args[args.index("-uuid") + 1]
        elif tool == "ssh":
            output = self.identity.encode()
        elif tool != "gpg":
            self.fail(f"unexpected command: {tool}")
        return subprocess.CompletedProcess(args, 0, output, b"")

    def test_private_boot_reconnect_and_restart(self):
        ssh = vm.ensure_vm(self.root)
        self.assertEqual(ssh[-1], "harness@127.0.0.1")
        self.assertIn("StrictHostKeyChecking=yes", ssh)
        self.assertIn("IdentityAgent=none", ssh)
        self.assertIn("HostKeyAlias=core-" + self.identity, ssh)
        self.assertEqual((self.guest / "known_hosts").read_text(),
                         f"core-{self.identity} ssh-ed25519 public-host\n")
        self.assertFalse(self.config["ssh_pwauth"])
        self.assertTrue(self.config["disable_root"])
        guard, = self.config["write_files"]
        self.assertIn("k3s.service.d/", guard["path"])
        self.assertIn("ExecStartPre=/usr/sbin/ip route replace blackhole 192.170.10.100/32", guard["content"])
        self.assertIn("adm", self.config["users"][0]["groups"])
        self.assertEqual(self.config["users"][0]["ssh_authorized_keys"], ["ssh-ed25519 public-client"])
        self.assertEqual(self.config["ssh_keys"]["ed25519_private"], "private-host")
        self.assertNotIn("private-client", str(self.config))
        for path in [self.root, *self.root.rglob("*")]:
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        qemu = next(cmd for cmd in self.commands if cmd[0] == vm.QEMU)
        self.assertIn("hostfwd=tcp:127.0.0.1:34567-:22", qemu[-1])
        self.assertEqual(qemu[qemu.index("-accel") + 1], "kvm")
        self.assertEqual(qemu[qemu.index("-m") + 1], "9216")
        self.assertLessEqual(int(qemu[qemu.index("-smp") + 1]), 6)
        self.assertNotIn("-device", qemu)
        self.commands.clear()
        self.assertEqual(vm.ensure_vm(self.root), ssh)
        self.assertEqual({x[0] for x in self.commands}, {"ssh"})
        self.online = False
        self.assertEqual(vm.ensure_vm(self.root), ssh)
        self.assertEqual([x for x in self.commands if x[0] != "ssh"], [qemu])

    def test_download_resumes_only_for_matching_signed_digest(self):
        partial = self.root / (self.checksum + ".part")

        def interrupted(args, **kwargs):
            if args[-1] == vm.RELEASE + vm.IMAGE:
                Path(args[args.index("--output") + 1]).write_bytes(self.image[:4])
                raise subprocess.TimeoutExpired(args, 1800)
            return self.command(args, **kwargs)

        self.run.side_effect = interrupted
        with self.assertRaisesRegex(HarnessError, "timed out"):
            vm.ensure_vm(self.root)
        self.assertFalse(self.guest.exists())
        self.assertEqual(partial.read_bytes(), self.image[:4])
        self.run.side_effect = self.command
        vm.ensure_vm(self.root)
        self.assertFalse(partial.exists())

    def test_invalid_complete_partial_falls_back_after_range_error(self):
        self.root.mkdir(mode=0o700)
        partial = self.root / (self.checksum + ".part")
        partial.touch(mode=0o600)
        partial.write_bytes(b"invalid complete partial")
        original = self.command

        def range_error_then_full(args, **kwargs):
            if args[0] == "curl" and "--continue-at" in args:
                self.commands.append(args)
                return subprocess.CompletedProcess(args, 33, b"", b"requested range not satisfiable")
            return original(args, **kwargs)

        self.run.side_effect = range_error_then_full
        vm.ensure_vm(self.root)
        image_calls = [cmd for cmd in self.commands if cmd[0] == "curl" and cmd[-1] == vm.RELEASE + vm.IMAGE]
        self.assertEqual(len(image_calls), 2)
        self.assertIn("--continue-at", image_calls[0])
        self.assertNotIn("--continue-at", image_calls[1])
        self.assertEqual(image_calls[1][image_calls[1].index("--max-filesize") + 1], str(2 * vm.GIB))
        self.assertEqual(sum(cmd[0] == "qemu-img" for cmd in self.commands), 1)
        self.assertFalse(partial.exists())

    def test_rejects_wrong_publisher_then_bad_image_before_conversion(self):
        self.signer = "A" * 40
        with self.assertRaisesRegex(HarnessError, "publisher"):
            vm.ensure_vm(self.root)
        self.assertNotIn(vm.RELEASE + vm.IMAGE, [args[-1] for args in self.commands])
        self.signer = vm.PUBLISHER
        self.image = b"tampered"
        with self.assertRaisesRegex(HarnessError, "SHA256"):
            vm.ensure_vm(self.root)
        self.assertFalse(self.guest.exists())
        self.assertNotIn("qemu-img", [args[0] for args in self.commands])

    def test_wrong_guest_and_replaced_pin_fail_closed(self):
        vm.ensure_vm(self.root)
        self.identity = "different"
        with self.assertRaisesRegex(HarnessError, "instance identity"):
            vm.ensure_vm(self.root)
        (self.guest / "known_hosts").write_text("other host")
        self.run.reset_mock()
        with self.assertRaisesRegex(HarnessError, "SSH identity"):
            vm.ensure_vm(self.root)
        self.run.assert_not_called()

    def test_failed_start_preserves_disk_for_retry(self):
        self.running.side_effect = [False, False]
        with self.assertRaisesRegex(HarnessError, "did not start"):
            vm.ensure_vm(self.root)
        self.running.side_effect = [False, True]
        vm.ensure_vm(self.root)
        self.assertEqual(sum(cmd[0] == "qemu-img" for cmd in self.commands), 1)

    def test_ram_headroom_is_required_only_when_starting(self):
        threshold = 21 * vm.GIB // 2
        self.ram.return_value = threshold - 1
        with self.assertRaisesRegex(HarnessError, "10.5 GiB"):
            vm.ensure_vm(self.root)
        self.assertFalse(self.online)
        self.ram.return_value = threshold
        ssh = vm.ensure_vm(self.root)
        self.ram.reset_mock()
        self.ram.return_value = 2 * vm.GIB
        self.assertEqual(vm.ensure_vm(self.root), ssh)
        self.ram.assert_not_called()
        self.online = False
        with self.assertRaisesRegex(HarnessError, "10.5 GiB"):
            vm.ensure_vm(self.root)
        self.assertFalse(self.online)

    def test_busy_root_never_provisions_or_stops(self):
        with vm._locked(self.root, create=True):
            for operation in (vm.ensure_vm, vm.stop_vm):
                with self.assertRaisesRegex(HarnessError, "already in progress"):
                    operation(self.root)
        self.run.assert_not_called()
        self.running.assert_not_called()

    def test_replaced_disk_is_not_booted_or_adopted(self):
        vm.ensure_vm(self.root)
        self.online = False
        disk = self.guest / "disk.raw"
        disk.rename(self.guest / "original")
        disk.touch(mode=0o600)
        disk.write_bytes(bytes(vm.DISK))
        self.run.reset_mock()
        with self.assertRaisesRegex(HarnessError, "disk changed"):
            vm.ensure_vm(self.root)
        self.run.assert_not_called()

    def test_rejected_ssh_pin_requests_shutdown_only_on_new_boot(self):
        def rejected(args, **kwargs):
            if args[0] == "ssh":
                return subprocess.CompletedProcess(args, 255, b"", b"Host key verification failed.")
            return self.command(args, **kwargs)

        self.run.side_effect = rejected
        self.running.side_effect = [False, True, True, True]
        with self.assertRaisesRegex(HarnessError, "host key verification"):
            vm.ensure_vm(self.root)
        self.assertEqual(self.running.call_args.kwargs, {"stop": True})
        self.running.reset_mock()
        with self.assertRaisesRegex(HarnessError, "host key verification"):
            vm.ensure_vm(self.root)
        self.running.assert_called_once()
        self.assertEqual(self.running.call_args.kwargs, {})

    def test_signature_verifier_failure_overrides_status_output(self):
        def failed(args, **kwargs):
            result = self.command(args, **kwargs)
            if args[0] == "gpgv":
                result.returncode = 1
            return result

        self.run.side_effect = failed
        with self.assertRaisesRegex(HarnessError, "gpgv failed"):
            vm.ensure_vm(self.root)
        self.assertFalse(self.guest.exists())
        self.assertNotIn(vm.RELEASE + vm.IMAGE, [args[-1] for args in self.commands])

    def test_private_directory_and_backing_reserve(self):
        self.root.symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaisesRegex(HarnessError, "owner-only"):
            vm.ensure_vm(self.root)
        self.root.unlink()
        self.usage.free = vm.DISK + 8 * vm.GIB - 1
        with self.assertRaisesRegex(HarnessError, "reserve"):
            vm.ensure_vm(self.root)
        self.run.assert_not_called()


class ControlTest(unittest.TestCase):
    def test_available_ram_uses_memavailable_in_kib(self):
        with patch.object(Path, "read_text", return_value="MemFree: 100 kB\nMemAvailable: 11010048 kB\n"):
            self.assertEqual(vm._available_ram(), 10.5 * vm.GIB)
        with patch.object(Path, "read_text", return_value="MemFree: 11010048 kB\n"):
            with self.assertRaisesRegex(HarnessError, "available host RAM"):
                vm._available_ram()

    def test_preflight_reports_platform_kvm_and_tools(self):
        with patch.object(vm.platform, "machine", return_value="aarch64"), \
                patch.object(vm.os, "access", return_value=False), \
                patch.object(vm.shutil, "which", return_value=None):
            missing = vm.requirements()
        self.assertIn("Linux x86-64", missing)
        self.assertIn("read/write access to /dev/kvm", missing)
        self.assertIn(vm.QEMU, missing)
        self.assertIn("gpgv", missing)

    def test_stop_only_powers_down_matched_monitor(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(tmp)
        (root / "guest").mkdir(mode=0o700)
        self.enterContext(patch.object(vm, "_state", return_value={"uuid": "ours"}))
        self.enterContext(patch.object(vm, "_private"))
        sock = self.enterContext(patch.object(vm.socket, "socket")).return_value.__enter__.return_value
        stream = sock.makefile.return_value.__enter__.return_value
        sock.connect.side_effect = ConnectionRefusedError
        vm.stop_vm(root)
        stream.write.assert_not_called()
        sock.connect.side_effect = None
        hello = [b'{"QMP":{}}', b'{"return":{}}']
        stream.readline.side_effect = [*hello, b'{"return":{"UUID":"other"}}']
        with self.assertRaisesRegex(HarnessError, "monitor identity"):
            vm.stop_vm(root)
        self.assertNotIn("system_powerdown", str(stream.write.call_args_list))
        stream.readline.side_effect = [*hello, b'{"return":{"UUID":"ours"}}',
                                       b'{"event":"POWERDOWN"}', b'{"return":{}}', b""]
        vm.stop_vm(root)
        self.assertEqual(json.loads(stream.write.call_args.args[0]), {"execute": "system_powerdown"})
