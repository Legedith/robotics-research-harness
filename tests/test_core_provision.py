"""Offline stage tests. No real package, network, cluster, Git or build tools."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "robotics_harness/resources/core/provision.sh"
OMTS = "343496162d5994aab22026ec9172d288aeaadd05"
CORE = "50927e35c5c85992b2a4d0b91dabb9cf4172b2d5"
DIGESTS = {
    "kubectl": "1e9045ec32bea85da43de85f0065358529ea7c7a152eca78154fba5b58c27d82",
    "bazel": "ca189f994f632c91c275443b8571652e3ea190fc2437a5798121ba7e5a9a2f29",
    "inctl": "71267364b311ea5ef6ad96dcc520f5305debb0995f9c877abb77f801524d5b7c",
    "setup_k3s.sh": "e91eb38ce500d9be8f905733ff863a3ae4e98e760092317f8b5415e29f30690d",
    "base.tar": "f5c560ff1189f96f05bb949133b134907ba977cb6f26b5fbdab582fa3b7ccd67",
}

# Only the stubs below and a short allowlist of local utilities are on PATH.
# The stub never executes the contents of an installer or a built artifact.
STUB = r"""#!/bin/bash
set -eu
name=${0##*/}
printf '%s %s\n' "$name" "$*" >> "$HOME/calls"
case "$name" in
    uname) echo "${ARCH-x86_64}" ;;
    dpkg) echo amd64 ;;
    id)
        case "$1" in
            -Gn) echo "${LAB_GROUPS-harness adm}" ;;
            -un) echo harness ;;
            *) exit 94 ;;
        esac ;;
    mv)
        if [[ ${3-} == "$HOME/.kube/config" ]]; then
            [[ -f k3s.pending && -f k3s.sha256 ]]
            [[ ${STOP_AT-} != before ]]
            real-mv "$@"
            [[ ${STOP_AT-} != after ]]
        else
            real-mv "$@"
        fi ;;
    df) printf 'header\ndisk 1 1 %s 1%% /\n' "${FREE-150000000}" ;;
    getent) echo "${LOOPBACK-127.0.0.1} STREAM localhost" ;;
    ss) echo "${LISTEN-}" ;;
    sudo)
        [[ $1 == -n ]]
        case "$2" in
            bash) [[ -z ${UNMANAGED-} ]] ;;
            -u) [[ $3 == harness && $4 == -g && $5 == adm && $6 == setsid ]]; shift 5; "$@" ;;
            install) cp "$5" "$6"; chmod 755 "$6" ;;
            systemctl|env) ;;
            *) exit 90 ;;
        esac ;;
    curl)
        while [[ $1 != -o ]]; do shift; done
        cp "$HOME/files/${2##*/}" "$2"
        if [[ ${CORRUPT-} == "${2##*/}" ]]; then echo bad >> "$2"; fi ;;
    setsid)
        [[ $1 == --wait && $2 == bash && $3 == */setup_k3s.sh ]]
        mkdir "$HOME/.kube"
        echo config > "$HOME/.kube/config"
        [[ -z ${FAIL_SETUP-} ]] ;;
    kubectl)
        case "$*" in
            'config rename-context k3s default')
                [[ $KUBECONFIG != "$HOME/.kube/config" && $(<"$KUBECONFIG") == config ]]
                echo "${RENAMED-default}" > "$KUBECONFIG"
                if [[ -n ${SWAP_CONFIG-} ]]; then echo unrelated > "$HOME/.kube/config"; fi
                [[ -z ${FAIL_RENAME-} ]] ;;
            'config view -o json') echo "$CONFIG" ;;
            *'get service'*) echo "${PORT-17080}" ;;
            'get namespace '*metadata.uid*) echo "${BASE_UID-local}" ;;
            'get namespace'*) echo "${EXISTING-}" ;;
            *'wait --for=condition=Available'*) [[ -z ${UNREADY-} ]] ;;
            *'wait '*|*'rollout status'*) ;;
            *) exit 91 ;;
        esac ;;
    tar) ;;
    sg) [[ -z ${INTERRUPT-} ]] ;;
    git)
        case "$1" in
            init) mkdir -p "$3/.git" ;;
            checkout)
                echo original > BUILD
                echo 8.8.0 > .bazelversion
                echo "INTRINSIC_CORE_COMMIT = \"$CORE\"" > MODULE.bazel ;;
            rev-parse) echo "$OMTS" ;;
            show) echo original ;;
            remote|fetch|lfs|diff) ;;
            *) exit 92 ;;
        esac ;;
    bazel)
        mkdir -p bazel-bin/lab_world_sim.dir bazel-bin/lab_probe
        echo solution > bazel-bin/lab_world_sim
        echo probe > bazel-bin/lab_probe/joint_probe
        chmod 755 bazel-bin/lab_world_sim bazel-bin/lab_probe/joint_probe
        echo "default_operation_mode: ${MODE-SIMULATION}" > bazel-bin/lab_world_sim.dir/solution_manifest.txtpb
        [[ -z ${INTERRUPT-} ]] ;;
    *) exit 93 ;;
esac
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "Ubuntu provisioning uses GNU coreutils and flock")
class ProvisionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.lab = self.home / ".robotics-core-lab"
        self.repo = self.lab / "omts"
        self.bin = self.home / "bin"
        files = self.home / "files"
        files.mkdir()
        self.bin.mkdir()
        self.lab.mkdir()
        (self.lab / "dedicated").touch()
        (self.home / "libxml2.so.2").touch()
        self.os_release = self.home / "os-release"
        self.os_release.write_text('ID=ubuntu\nVERSION_ID="26.04"\n')
        self.log = self.home / "calls"
        self.log.touch()
        kit = self.lab / "kit/examples/intrinsic-core"
        kit.mkdir(parents=True)
        for name in ("BUILD.probe", "world_sim.bazel", "joint_probe.py"):
            shutil.copyfile(ROOT / "examples/intrinsic-core" / name, kit / name)
        for name in "awk cat chmod cmp cp cut flock grep mkdir mktemp python3 rm sha256sum touch".split():
            (self.bin / name).symlink_to(shutil.which(name))
        (self.bin / "real-mv").symlink_to(shutil.which("mv"))
        for name in "curl df dpkg getent git id mv setsid sg ss sudo tar uname".split():
            (self.bin / name).write_text(STUB)
            (self.bin / name).chmod(0o755)

        # Redirect fixed system paths in a temporary copy, not via production
        # environment switches. Keep real sha256sum over synthetic downloads.
        script = SCRIPT.read_text().replace("/etc/os-release", str(self.os_release))
        script = script.replace("/usr/local/bin", str(self.bin))
        script = script.replace("/usr/lib/x86_64-linux-gnu", str(self.home))
        if os.geteuid() == 0:
            script = script.replace("(( EUID != 0 ))", "true")
        for name, digest in DIGESTS.items():
            self.assertIn(digest, script)
            data = STUB.encode() if name in ("bazel", "kubectl") else name.encode()
            (files / name).write_bytes(data)
            script = script.replace(digest, hashlib.sha256(data).hexdigest())
        (self.lab / "provision.sh").write_text(script)
        self.cluster = {"server": "https://127.0.0.1:6443"}

    def stage(self, *args, ok=True, **env):
        config = {"current-context": "default", "contexts": [{"name": "default", "context": {"cluster": "k3s"}}],
                  "clusters": [{"name": "k3s", "cluster": self.cluster}]}
        settings = dict(HOME=str(self.home), PATH=str(self.bin), OMTS=OMTS, CORE=CORE,
                        CONFIG=json.dumps(config))
        settings.update(env)
        before = len(self.log.read_text())
        result = subprocess.run(["/bin/bash", "provision.sh", *args], cwd=self.lab, env=settings,
                                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=10)
        calls = self.log.read_text()[before:]
        self.assertEqual(result.returncode == 0, ok, (args, result.stderr, calls))
        return calls

    def test_syntax_and_bad_invocations(self):
        subprocess.run(["/bin/bash", "-n", SCRIPT], check=True)
        for args in ((), ("unknown",), ("deploy", "--operation_mode=real")):
            self.assertEqual(self.stage(*args, ok=False), "")
        marker = self.lab / "dedicated"
        marker.unlink()
        for stage in ("dependencies", "runtime", "sources", "build", "deploy"):
            self.assertEqual(self.stage(stage, ok=False), "")
        marker.symlink_to(self.os_release)
        self.assertEqual(self.stage("runtime", ok=False), "")

    def test_wrong_host_and_inherited_configuration(self):
        for env in ({"ARCH": "aarch64"}, {"HOME": "/"}, {"KUBECONFIG": "other"},
                    {"K3S_URL": "https://elsewhere.invalid"}, {"INSTALL_K3S_EXEC": "agent"}):
            self.assertNotIn("sudo", self.stage("dependencies", ok=False, **env))
        self.os_release.write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
        self.assertNotIn("sudo", self.stage("dependencies", ok=False))

    def test_unmanaged_or_busy_machine(self):
        self.assertNotIn("curl", self.stage("runtime", ok=False, UNMANAGED="1"))
        self.assertNotIn("curl", self.stage("runtime", ok=False, LISTEN="occupied"))
        (self.home / ".kube").mkdir()
        config = self.home / ".kube/config"
        config.write_text("existing")
        for stage in ("dependencies", "runtime"):
            self.assertNotIn("sudo", self.stage(stage, ok=False))
        self.assertEqual(config.read_text(), "existing")

    def test_digest_checks_and_resume(self):
        self.assertNotIn("sudo -n install", self.stage("dependencies", ok=False, CORRUPT="kubectl"))
        partial = self.stage("dependencies", ok=False, CORRUPT="bazel")
        self.assertIn("v1.36.2/bin/linux/amd64/kubectl", partial)
        self.assertFalse((self.bin / "bazel").exists())
        self.assertIn("/20261022.0/inctl-linux-amd64", self.stage("dependencies"))
        self.assertNotIn("curl -q", self.stage("dependencies"))
        self.assertNotIn("setsid", self.stage("runtime", ok=False, CORRUPT="setup_k3s.sh"))
        first = self.stage("runtime", ok=False, CORRUPT="base.tar")
        self.assertIn("kubectl config rename-context k3s default", first)
        self.assertNotIn("tar -C", first)
        self.assertNotIn("setsid", self.stage("runtime", ok=False, EXISTING="namespace/app-intrinsic-base"))
        self.assertIn("exec ./intrinsic-base", self.stage("runtime", ok=False, UNREADY="yes"))
        calls = self.stage("runtime")
        self.assertNotIn("curl", calls)
        self.assertNotIn("sg containerd", calls)
        self.assertIn("Available deployments", calls)
        (self.home / ".kube/config").write_text("different")
        self.assertNotIn("kubectl", self.stage("runtime", ok=False))

    def test_failed_setup_does_not_authorize_existing_config(self):
        self.stage("dependencies")
        calls = self.stage("runtime", ok=False, FAIL_SETUP="1", LAB_GROUPS="harness")
        self.assertIn("sudo -n -u harness -g adm setsid", calls)
        self.assertFalse((self.lab / "k3s.pending").exists())
        self.assertNotIn("kubectl", self.stage("runtime", ok=False))

    def test_failed_rename_resumes_only_from_pinned_setup(self):
        self.stage("dependencies")
        calls = self.stage("runtime", ok=False, FAIL_RENAME="1")
        self.assertIn("setsid --wait bash", calls)
        self.assertNotIn("sudo -n -u", calls)
        self.assertIn("kubectl config rename-context", calls)
        self.assertNotIn("kubectl wait", calls)
        config = self.home / ".kube/config"
        self.assertEqual(config.read_bytes(), b"config\n")
        self.assertEqual(list(config.parent.iterdir()), [config])
        pending = self.lab / "k3s.pending"
        self.assertEqual(pending.read_text().strip(), hashlib.sha256(config.read_bytes()).hexdigest())
        self.assertFalse((self.lab / "k3s.sha256").exists())
        config.write_text("unrelated")
        self.assertNotIn("kubectl", self.stage("runtime", ok=False))
        self.assertEqual(config.read_text(), "unrelated")
        config.write_text("config\n")
        calls = self.stage("runtime")
        self.assertNotIn("setsid", calls)
        self.assertIn("kubectl config rename-context", calls)
        self.assertIn("exec ./intrinsic-base", calls)
        self.assertEqual(config.read_text(), "default\n")
        self.assertFalse(pending.exists())

    def test_rename_does_not_overwrite_changed_config(self):
        self.stage("dependencies")
        calls = self.stage("runtime", ok=False, SWAP_CONFIG="1")
        self.assertNotIn("kubectl wait", calls)
        self.assertEqual((self.home / ".kube/config").read_text(), "unrelated\n")
        self.assertNotIn("kubectl", self.stage("runtime", ok=False))

    def test_resume_either_side_of_atomic_replacement(self):
        self.stage("dependencies")
        config = self.home / ".kube/config"
        self.stage("runtime", ok=False, STOP_AT="before")
        self.assertEqual(config.read_text(), "config\n")
        expected = hashlib.sha256(b"default\n").hexdigest()
        self.assertEqual((self.lab / "k3s.sha256").read_text().strip(), expected)
        self.assertNotIn("kubectl wait", self.stage("runtime", ok=False, RENAMED="other"))
        self.assertEqual(config.read_text(), "config\n")
        self.stage("runtime", ok=False, STOP_AT="after")
        self.assertEqual(config.read_text(), "default\n")
        self.assertTrue((self.lab / "k3s.pending").exists())
        calls = self.stage("runtime")
        self.assertNotIn("setsid", calls)
        self.assertNotIn("rename-context", calls)
        self.assertIn("exec ./intrinsic-base", calls)
        self.assertFalse((self.lab / "k3s.pending").exists())

    def test_interrupted_base_is_not_replaced(self):
        self.stage("dependencies")
        self.assertIn("exec ./intrinsic-base", self.stage("runtime", ok=False, INTERRUPT="1"))
        self.assertNotIn("curl", self.stage("runtime", ok=False))

    def test_sources_reusable_without_overwriting_edits(self):
        calls = self.stage("sources")
        self.assertIn("git fetch --no-tags --depth=1 origin " + OMTS, calls)
        self.assertIn("git lfs pull", calls)
        self.assertNotIn("checkout", self.stage("sources"))
        build = self.repo / "BUILD"
        self.assertEqual(build.read_text().count('name = "lab_world_sim"'), 1)
        self.stage("sources", ok=False, OMTS="wrong")
        build.write_text("user edit")
        self.stage("sources", ok=False)
        self.assertEqual(build.read_text(), "user edit")

    def test_build_limits_and_rejection_of_stale_outputs(self):
        self.stage("dependencies")
        self.stage("sources")
        for free in ("10", "invalid"):
            self.assertNotIn("bazel --", self.stage("build", ok=False, FREE=free))
        for mode in ("REAL", "SIMULATION_EXTRA", "SIMULATION\ndefault_operation_mode: REAL"):
            self.stage("build", ok=False, MODE=mode)
            self.assertFalse((self.lab / "built.sha256").exists())
        calls = self.stage("build")
        self.assertIn("--jobs=1 ", calls)
        self.assertIn("//:lab_world_sim //lab_probe:joint_probe", calls)
        self.assertNotIn("sg containerd", calls)
        self.stage("build", ok=False, INTERRUPT="1")
        self.assertNotIn("kubectl", self.stage("deploy", ok=False))
        self.stage("build")
        (self.repo / "bazel-bin/lab_world_sim").write_text("changed")
        self.assertNotIn("kubectl", self.stage("deploy", ok=False))

    def test_deploy_only_to_managed_loopback_in_sim(self):
        self.stage("dependencies")
        self.stage("sources")
        self.stage("build")
        self.assertNotIn("sg ", self.stage("deploy", ok=False))
        self.stage("runtime")
        for bad in ({"server": "https://remote.invalid"}, {"proxy-url": "https://proxy.invalid"},
                    {"insecure-skip-tls-verify": True}):
            original = self.cluster
            self.cluster = original | bad
            self.assertNotIn("kubectl wait", self.stage("deploy", ok=False))
            self.cluster = original
        for env in ({"LOOPBACK": "192.0.2.1"}, {"PORT": "80"}, {"UNREADY": "1"}, {"BASE_UID": "other"}):
            self.assertNotIn("sg ", self.stage("deploy", ok=False, **env))
        calls = self.stage("deploy")
        self.assertEqual([line for line in calls.splitlines() if line.startswith("sg ")], [
            "sg containerd -c exec ./bazel-bin/lab_world_sim --address=localhost:17080 --operation_mode=sim"])
        self.assertNotIn("--exercise", calls)
        manifest = self.repo / "bazel-bin/lab_world_sim.dir/solution_manifest.txtpb"
        manifest.write_text("default_operation_mode: REAL\n")
        self.assertNotIn("sg ", self.stage("deploy", ok=False))
