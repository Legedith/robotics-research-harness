# Intrinsic Core: offline preflight

Does a Core API source tree contain the interfaces we intend to inspect?
Can the adapter distinguish operation status from evidence of assembly?
This Linux example never contacts a workcell. Only the initial public tree download needs a network.

From the harness checkout with Python 3.11+:

```sh
set -eu
rev=b602f934667b231bd3fc1a4d0dec4cc1962ed618
lab=$(mktemp -d)
curl -fsSL "https://api.github.com/repos/intrinsic-ai/intrinsic-core/git/trees/$rev?recursive=1" -o "$lab/tree.json"
python3 examples/intrinsic-core/snapshot.py "$lab/tree.json" "$lab/input" /
python3 -m robotics_harness init "$lab/project" --task 'Inspect Core interfaces and replay operation metadata' --success 'Identify declared interfaces and reject unsupported insertion claims'
plan=$(python3 -m robotics_harness prepare "$lab/project" "$lab/input/experiment.json")
id=$(printf '%s' "$plan" | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
python3 -m robotics_harness run "$lab/project" "$id"
python3 -m robotics_harness verify "$lab/project" "$id"
cat "$lab/project/.harness/runs/$id/attempts/1/result.json"
```

Replace / in the snapshot command with the actual planned installation volume.
Keep the project private: harness execution receipts can contain host paths.
Check both verdict and integrity. The snapshot checks reported revision and truncation,
not authenticity of an arbitrary JSON file. Blob IDs indicate source presence, not
protobuf compatibility, service availability, installation or loading.
The six synthetic cases use decoded camelCase enum names, not binary protobufs.
[RunMetadata](https://github.com/intrinsic-ai/intrinsic-core/blob/b602f934667b231bd3fc1a4d0dec4cc1962ed618/intrinsic_apis/intrinsic/executive/proto/run_metadata.proto)
deprecates behaviorTreeState. A successful operation is not independent seating evidence.
[REALITY](https://github.com/intrinsic-ai/intrinsic-core/blob/b602f934667b231bd3fc1a4d0dec4cc1962ed618/intrinsic_apis/intrinsic/executive/proto/executive_execution_mode.proto)
can describe a simulator or hardware.

## Baseline and release gates

19 Dec 2026, harness base 5fa8e32, Ubuntu 24.04.4 x86-64, i7-9750H,
15.4 GiB visible RAM, GTX 1660 Ti 6144 MiB. One offline run with Python 3.12.3:
7 paths present, 6 controls passed, 0.076 s runner elapsed, 27,364 KiB process
peak RSS. This is not a Core runtime benchmark. Root had 346,021,888 bytes
free; k3s, inctl and ros2 were absent from PATH.

1. **Core environment:** provision a separate Linux volume with at least 100 GB free.
   The [README](https://github.com/intrinsic-ai/intrinsic-core/tree/b602f934667b231bd3fc1a4d0dec4cc1962ed618)
   lists 24.04 but [setup](https://github.com/intrinsic-ai/intrinsic-core/blob/b602f934667b231bd3fc1a4d0dec4cc1962ed618/developer_resources/learn/tutorials/getting_started.md)
   requires 26.04 and names release 20261022.0. Resolve release versus main before
   provisioning; pin matching runtime, CLI and schema digests. Start with a small
   simulated fixture, no perception, serial builds, no hardware routes. Record pod
   readiness, cold startup, disk delta, RAM/VRAM peaks and simulation clock rate.
2. **Harness adapter:** capture read-only installed asset versions, skill/resource
   bindings and Executive operation metadata. Compare requested and loaded trees
   by node type, parameters, ordered children and bindings; unresolved Any payloads
   remain unknown. Link snapshots by operation ID and time, not filenames.
3. **Cable application:** the legacy converter names intrinsic_proto.assets.v1.CreateInstalledAssetRequest,
   still present in installed_assets.proto. That does not resolve opaque skill parameters.
   Obtain an authorized tree export and descriptor set; compare dependency IDs,
   frame conventions and controller contracts before porting. Use an independently
   modeled known-pose connector and require a run-matched correct-port observer event;
   include wrong-port and missing-event controls. Then test compliance and offsets.
   Core's Apache-2.0 label does not clear third-party models or competition assets.
   Keep exports, meshes, weights and recordings private pending per-file rights review.
4. **Benchmark:** pair native-skills and harness-assisted investigations on the same
   blinded failures, fresh sessions, model, seeds, time and token limits. Score against
   held-out causes and outcomes; record unsupported claims, interventions, elapsed
   time, tokens and repeat agreement, including inconclusive trials.
5. **Upstream:** compare one versus two build jobs on identical cold and incremental
   builds. Record failure, memory peak, wall time and time per verified experiment;
   retain collision and contact settings. Propose a change only after matched repeats.
6. **Application release:** clear public perception assets, test fusion, acquisition,
   pairing, both connector types and recovery before publishing reproducible scenes.
