# Core Cold-Start Qualification

This runbook qualifies a fresh, dedicated Ubuntu 26.04 amd64 Core simulation
lab. Mock tests are not a substitute for this native qualification. **A real
cold VM/native run has not yet been performed.**

## Prerequisites

- Use a disposable, dedicated Ubuntu 26.04 x86-64 target, or an isolated QEMU
  guest created by `lab setup --backend vm`. Do not repurpose a personal laptop
  or an existing Kubernetes/Core machine.
- For the managed VM, verify Linux x86-64, read/write `/dev/kvm`, QEMU,
  `qemu-img`, `genisoimage`, SSH tools, `curl`, `gpgv`, at least 10.5 GiB
  available host RAM when starting, and a backing volume with the reported
  reserve. Do not bypass `lab doctor` or resource checks.
- The target needs outbound HTTPS to the explicitly pinned Ubuntu, GitHub,
  Kubernetes, Istio, and Intrinsic artifact endpoints used by the installer;
  passwordless noninteractive sudo for the dedicated unprivileged lab user;
  and at least 60 GiB free in the lab filesystem. The provisioner separately
  checks each filesystem before large operations.
- Keep project, lab state, logs, credentials, and generated artifacts private.
  Do not pass inherited Kubernetes configuration or adopt existing services.

## Run

1. Start with `python3 -B -m robotics_harness lab doctor` and review the
   selected backend, host identity, disk/RAM preflight, and any existing target
   indicators. Resolve every refusal; do not force setup past it.
2. On an isolated VM, use the normal managed-VM setup path. On native Ubuntu,
   proceed only after explicitly designating a disposable dedicated target.
   Run one setup operation at a time and retain its report and stage logs
   privately.
3. Let the normal setup perform `dependencies`, `runtime`, `sources`, `build`,
   and `deploy`. Do not invoke the provisioner directly, launch a second setup,
   or manually repair a partial stage while the setup process is active.
4. After setup returns, inspect the report and use read-only status/doctor
   commands. Confirm the recorded target/backend, all five stages complete,
   local loopback K3s context, Ready node, available Core base deployments,
   ready ingress gateway on port 17080, and loaded simulation resources. The
   setup report must show its bounded simulation check completed; a green
   `kubectl` listing or successful deploy command alone is not acceptance.
5. Re-run setup against the same managed target to qualify idempotent reuse.
   It must not reinstall K3s, replace the pinned kubeconfig, duplicate source
   edits, rebuild unnecessarily when the journal says complete, or deploy to a
   non-loopback cluster. Confirm status remains healthy afterward.

## Pass Conditions

- A genuinely fresh target completes setup without manual edits or weakened
  checks, and the report identifies the intended isolated simulation target.
- Runtime checks establish the pinned installer produced a single `default`
  context targeting `https://127.0.0.1:6443`; K3s is active, its node is Ready,
  the Core ingress deployment is available at port 17080, and the base
  namespace/deployments are ready.
- Sources, build receipt, SIMULATION manifest, deploy, and post-deploy loaded
  resource checks all pass. No real-mode address or hardware path is reachable
  from the managed VM.
- A second setup succeeds with the same target and retains the healthy state.

## Safe Stops

- Stop before provisioning on any identity, OS/version/architecture, existing
  cluster, port collision, inherited Kubernetes environment, isolation, free
  space, RAM, KVM, or privilege refusal. Do not remove or overwrite the cause.
- If K3s setup or base installation was interrupted, preserve state and logs.
  The installer intentionally refuses to adopt an unmanaged/interrupted base
  or an existing cluster. Inspect and resolve under the lab recovery procedure;
  do not uninstall/reinstall or delete Kubernetes state as a retry shortcut.
- If SSH host identity, VM identity, kubeconfig digest/context, source pins,
  build receipt, manifest, route isolation, node readiness, or service readiness
  differs, stop before deploy or motion and retain the evidence privately.
- On timeout or uncertain command completion, do not start a competing setup or
  repeat a motion. Check the existing process and read-only status first.
- Never qualify on hardware or infer task success from deploy completion,
  screenshots, depth, or controller completion alone.
