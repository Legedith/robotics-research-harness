#!/usr/bin/env bash
# One stage per invocation. The caller owns the journal, machine identity,
# network/hardware isolation and explicit dedicated-machine consent.
set -euo pipefail
umask 077

die() {
    printf 'Core lab: %s\n' "$*" >&2
    exit 1
}

[[ $# == 1 ]] || die 'expected one stage'
case "$1" in
    dependencies|runtime|sources|build|deploy) ;;
    *) die 'unknown stage' ;;
esac
[[ ${HOME:-} == /* && $HOME != / ]] || die 'invalid HOME'
lab=$HOME/.robotics-core-lab
[[ $(pwd -P) == "$lab" && -O . && -f dedicated && -O dedicated && ! -L dedicated ]] ||
    die 'run in the explicitly dedicated lab directory with its dedicated marker'
(( EUID != 0 )) || die 'run as the unprivileged lab user'
[[ $(uname -m) == x86_64 && $(dpkg --print-architecture) == amd64 ]] ||
    die 'requires amd64'
grep -Fxq 'ID=ubuntu' /etc/os-release && grep -Fxq 'VERSION_ID="26.04"' /etc/os-release ||
    die 'requires Ubuntu 26.04'
[[ -z ${KUBECONFIG+x}${!K3S_*}${!INSTALL_K3S_*}${!KUBERNETES_*}${!HELM_KUBE*} ]] ||
    die 'refusing inherited Kubernetes configuration'
unset CDPATH GIT_DIR GIT_WORK_TREE GIT_LFS_SKIP_SMUDGE
export GIT_TERMINAL_PROMPT=0
export NO_PROXY=localhost,127.0.0.1,::1 no_proxy=localhost,127.0.0.1,::1
export no_grpc_proxy=$no_proxy
exec 9<.
flock -n 9 || die 'another stage is running'

kit=$lab/kit/examples/intrinsic-core
repo=$lab/omts
omts=343496162d5994aab22026ec9172d288aeaadd05
core=50927e35c5c85992b2a4d0b91dabb9cf4172b2d5
release=https://github.com/intrinsic-ai/intrinsic-core/releases/download/20261022.0
bazel_sha=ca189f994f632c91c275443b8571652e3ea190fc2437a5798121ba7e5a9a2f29
manifest=bazel-bin/lab_world_sim.dir/solution_manifest.txtpb
solution=bazel-bin/lab_world_sim
probe=bazel-bin/lab_probe/joint_probe
work=$(mktemp -d "$lab/.stage.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
export TMPDIR=$work

space() {
    local available
    available=$(df -Pk "$1" | awk 'NR == 2 {print $4}')
    [[ $available =~ ^[0-9]+$ ]] && (( 10#$available >= $2 * 1024 * 1024 )) ||
        die "need at least $2 GiB free on the filesystem containing $1"
}

check_digest() {
    printf '%s  %s\n' "$1" "$2" | sha256sum -c --quiet
}

fetch() {
    curl -q -fsSL --proto '=https' --retry 3 --connect-timeout 30 -o "$work/$1" "$2"
    check_digest "$3" "$work/$1"
}

install_cli() {
    local exe=/usr/local/bin/$1
    if [[ -e $exe || -L $exe ]]; then
        [[ -f $exe && -x $exe && ! -L $exe ]] && check_digest "$3" "$exe" ||
            die "refusing to replace existing $1"
        return
    fi
    fetch "$@"
    sudo -n install -m 0755 "$work/$1" "$exe"
}

# The upstream setup script would otherwise merge kubeconfigs and reconfigure
# an existing k3s. Check privileged paths as root, including dangling links.
require_fresh() {
    [[ ! -L $HOME/.kube && ! -e $HOME/.kube/config && ! -L $HOME/.kube/config ]] ||
        die 'existing kubeconfig'
    if command -v k3s >/dev/null; then
        die 'existing k3s installation'
    fi
    sudo -n bash -c '
        for path in /etc/rancher /var/lib/rancher /run/k3s /etc/kubernetes \
                    /var/lib/kubelet /var/snap/microk8s /etc/systemd/system/k3s*.service; do
            [[ ! -e $path && ! -L $path ]] || exit 1
        done
    ' || die 'cannot establish a fresh machine without an existing cluster'
}

dependencies() {
    require_fresh
    space "$lab" 55
    space /var/lib 12
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get update
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y \
        ca-certificates curl git git-lfs iproute2 iptables util-linux-extra \
        build-essential patch pkg-config python3 zip unzip xz-utils libxml2-16
    # Upstream Ubuntu 26.04 compatibility requirement for the LLVM toolchain.
    local xml=/usr/lib/x86_64-linux-gnu/libxml2.so
    if [[ ! -e $xml.2 ]]; then
        [[ -f $xml.16 ]] || die 'missing libxml2.so.16'
        sudo -n ln -s "$xml.16" "$xml.2"
    fi
    # Bazel's intrinsic-core git_override also needs the LFS filter.
    git lfs install --skip-repo
    # k3s's bundled kubectl prefers the system config over ~/.kube/config.
    # Install the matching upstream client first to keep later probes on
    # the unprivileged user's pinned context, including after a reboot.
    install_cli kubectl https://dl.k8s.io/release/v1.36.2/bin/linux/amd64/kubectl \
        1e9045ec32bea85da43de85f0065358529ea7c7a152eca78154fba5b58c27d82
    install_cli bazel https://releases.bazel.build/8.8.0/release/bazel-8.8.0-linux-x86_64 "$bazel_sha"
    install_cli inctl "$release/inctl-linux-amd64" \
        71267364b311ea5ef6ad96dcc520f5305debb0995f9c877abb77f801524d5b7c
}

# Only trust the single local kubeconfig produced by our successful setup.
# Verify its digest before asking kubectl to talk to any server.
local_cluster() {
    export KUBECONFIG=$HOME/.kube/config
    [[ -f $lab/k3s.sha256 && ! -L $lab/k3s.sha256 && ! -L $HOME/.kube &&
        -f $KUBECONFIG && ! -L $KUBECONFIG ]] ||
        die 'no managed k3s configuration'
    check_digest "$(<"$lab/k3s.sha256")" "$KUBECONFIG" || die 'changed kubeconfig'
    kubectl config view -o json | python3 -I -c '
import json, sys
cfg = json.load(sys.stdin)
ctx, = cfg["contexts"]
cluster, = cfg["clusters"]
server = cluster["cluster"]
if (cfg["current-context"] != "default" or ctx["name"] != "default" or
    ctx["context"]["cluster"] != cluster["name"] or
    server.get("server") != "https://127.0.0.1:6443" or
    server.get("proxy-url") or server.get("insecure-skip-tls-verify")):
    sys.exit("Expected isolated loopback k3s")
'
    getent ahosts localhost | awk '
        $1 != "127.0.0.1" && $1 != "::1" {exit 1}
        END {if (!NR) exit 1}' || die 'localhost must resolve only to loopback'
    sudo -n systemctl is-active --quiet k3s
    kubectl wait --for=condition=Ready nodes --all --timeout=180s
    kubectl -n app-ingress rollout status deployment/istio-ingressgateway --timeout=180s
    [[ $(kubectl -n app-ingress get service istio-ingressgateway \
        -o 'jsonpath={.spec.ports[?(@.port==17080)].port}') == 17080 ]] ||
        die 'missing local Core gateway'
}

base_uid() {
    local uid
    uid=$(kubectl get namespace app-intrinsic-base -o 'jsonpath={.metadata.uid}')
    [[ -n $uid ]] || die 'missing Core base namespace identity'
    printf '%s\n' "$uid"
}

base_ready() {
    [[ -f $lab/base.installed ]] || die 'base not installed by this lab'
    base_uid > "$work/base.uid"
    cmp "$lab/base.installed" "$work/base.uid" || die 'Core base namespace changed'
    kubectl -n app-intrinsic-base wait --for=condition=Available deployments --all --timeout=300s
}

config_digest() {
    [[ ! -L $HOME/.kube && -f $1 && ! -L $1 ]] || die 'invalid kubeconfig'
    sha256sum < "$1" | cut -d' ' -f1
}

rename_context() (
    local config=$HOME/.kube/config current staged renamed
    [[ -f k3s.pending && ! -L k3s.pending ]] || die 'invalid k3s setup receipt'
    current=$(config_digest "$config")
    if [[ -e k3s.sha256 || -L k3s.sha256 ]]; then
        [[ -f k3s.sha256 && ! -L k3s.sha256 ]] || die 'invalid k3s rename receipt'
        if [[ $current == "$(<k3s.sha256)" ]]; then
            # The replacement completed before the interruption.
            rm k3s.pending
            return
        fi
    fi
    [[ $current == "$(<k3s.pending)" ]] || die 'changed kubeconfig'
    staged=$(mktemp -d "$HOME/.kube/.rename.XXXXXXXX")
    trap 'rm -rf -- "$staged"' EXIT
    cp "$config" "$staged/config"
    check_digest "$current" "$staged/config" || die 'changed kubeconfig'
    KUBECONFIG="$staged/config" kubectl config rename-context k3s default
    renamed=$(config_digest "$staged/config")
    # Pin both sides before the same-filesystem replacement. On a retry,
    # never change a previously pinned destination.
    if [[ -e k3s.sha256 ]]; then
        [[ $renamed == "$(<k3s.sha256)" ]] || die 'changed rename result'
    else
        printf '%s\n' "$renamed" > "$work/config.sha"
        mv -T "$work/config.sha" k3s.sha256
    fi
    [[ $(config_digest "$config") == "$current" ]] || die 'changed kubeconfig'
    mv -T "$staged/config" "$config"
    rm k3s.pending
)

runtime() {
    if [[ ! -e k3s.sha256 && ! -L k3s.sha256 && ! -e k3s.pending && ! -L k3s.pending ]]; then
        require_fresh
        local listeners
        listeners=$(ss -H -lnt '( sport = :6443 or sport = :17080 )')
        [[ -z $listeners ]] || die 'Kubernetes or Core port already occupied'
        space /var/lib 12
        fetch setup_k3s.sh \
            "https://raw.githubusercontent.com/intrinsic-ai/intrinsic-core/$core/intrinsic_runtime/setup_k3s.sh" \
            e91eb38ce500d9be8f905733ff863a3ae4e98e760092317f8b5415e29f30690d
        # Upstream reads a root:adm 0640 kubeconfig. Managed users already
        # have adm; only request the extra group on native targets without it.
        local -a run_as=()
        if [[ " $(id -Gn) " != *" adm "* ]]; then
            run_as=(sudo -n -u "$(id -un)" -g adm)
        fi
        "${run_as[@]}" setsid --wait bash "$work/setup_k3s.sh" </dev/null
        config_digest "$HOME/.kube/config" > "$work/config.sha"
        mv -T "$work/config.sha" k3s.pending
    fi
    if [[ -e k3s.pending || -L k3s.pending ]]; then
        rename_context
    fi
    local_cluster
    if [[ ! -f base.installed ]]; then
        local existing
        existing=$(kubectl get namespace app-intrinsic-base --ignore-not-found -o name)
        [[ -z $existing && ! -e base.installing ]] ||
            die 'unmanaged or interrupted Core base install; inspect the lab'
        space "$lab" 6
        space /var/lib 10
        fetch base.tar "$release/intrinsic-base-linux-amd64.tar" \
            f5c560ff1189f96f05bb949133b134907ba977cb6f26b5fbdab582fa3b7ccd67
        mkdir "$work/base"
        tar -C "$work/base" -xf "$work/base.tar"
        touch base.installing
        # setup_k3s added the user to containerd after this login began.
        (cd "$work/base" && sg containerd -c 'exec ./intrinsic-base' </dev/null)
        base_uid > base.installing
        mv base.installing base.installed
    fi
    base_ready
}

verify_sources() {
    [[ -d $repo/.git && ! -L $repo && ! -L $repo/.git ]] || die 'expected local OMTS checkout'
    cd "$repo"
    [[ $(git rev-parse HEAD) == "$omts" && $(<.bazelversion) == 8.8.0 ]] ||
        die 'unexpected OMTS or Bazel version'
    grep -Fxq "INTRINSIC_CORE_COMMIT = \"$core\"" MODULE.bazel || die 'unexpected Core revision'
    git diff --quiet HEAD -- . ':(exclude)BUILD' || die 'changed OMTS sources'
    git show HEAD:BUILD > "$work/expected"
    printf '\n' >> "$work/expected"
    cat "$kit/world_sim.bazel" >> "$work/expected"
    cmp "$work/expected" BUILD
    cmp "$kit/BUILD.probe" lab_probe/BUILD
    cmp "$kit/joint_probe.py" lab_probe/joint_probe.py
    [[ ! -e BUILD.bazel && ! -e lab_probe/BUILD.bazel ]] || die 'unexpected BUILD override'
}

sources() {
    if [[ ! -e $repo && ! -L $repo ]]; then
        space "$lab" 10
        # Publish only a complete, pinned tree. Never reset an existing tree
        # or append the simulation target again on a retry.
        git init -q "$work/omts"
        cd "$work/omts"
        git remote add origin https://github.com/intrinsic-ai/intrinsic-omts.git
        git fetch --no-tags --depth=1 origin "$omts"
        GIT_LFS_SKIP_SMUDGE=1 git checkout --detach "$omts"
        git lfs pull
        git lfs fsck
        git diff --exit-code HEAD -- BUILD
        mkdir lab_probe
        cp "$kit/BUILD.probe" lab_probe/BUILD
        cp "$kit/joint_probe.py" lab_probe/
        printf '\n' >> BUILD
        cat "$kit/world_sim.bazel" >> BUILD
        cd "$lab"
        mv -T "$work/omts" "$repo"
    fi
    verify_sources
}

simulation() {
    [[ -x $solution && -x $probe && -s $manifest ]] || die 'missing build outputs'
    awk '
        /^[[:space:]]*default_operation_mode[[:space:]]*:/ {
            count++
            if ($0 != "default_operation_mode: SIMULATION") bad=1
        }
        END {exit (count != 1 || bad)}' "$manifest" || die 'expected SIMULATION manifest'
}

build() {
    verify_sources
    space "$lab" 30
    check_digest "$bazel_sha" /usr/local/bin/bazel
    rm -f "$lab/built.sha256"
    # Batch releases the JVM even after a failed build, retaining the disk cache.
    /usr/local/bin/bazel --batch --nosystem_rc --nohome_rc --host_jvm_args=-Xmx1400m \
        build --jobs=1 --loading_phase_threads=1 --local_resources=memory=3200 \
        //:lab_world_sim //lab_probe:joint_probe
    simulation
    sha256sum "$solution" "$manifest" "$probe" > "$work/built"
    mv "$work/built" "$lab/built.sha256"
}

deploy() {
    verify_sources
    simulation
    sha256sum "$solution" "$manifest" "$probe" > "$work/current"
    cmp "$lab/built.sha256" "$work/current" || die 'missing or changed build receipt'
    space /var/lib 8
    space "$lab" 4
    local_cluster
    base_ready
    sg containerd -c 'exec ./bazel-bin/lab_world_sim --address=localhost:17080 --operation_mode=sim' </dev/null
}

"$1"
