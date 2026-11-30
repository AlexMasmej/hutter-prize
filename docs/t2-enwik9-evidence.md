# fx2-cmix-T2 evidence

The only open GitHub item on 2026-11-29 was draft pull request #1, an infrastructure deploy. No compression submission was open. This file records why fx2-cmix-T2 is the candidate and what was measured on this machine.

The counted score is compressor bytes plus the self-extracting archive. A self-extracting archive embeds the decoder, so decoder bytes are zero. Empty option lists add nothing. `research.hutter.score` is the function the worker uses.

| Artifact | Bytes |
| --- | ---: |
| July 24, 2026 fx2-cmix-T reference | 100,424,672 |
| T2 compressor `comp9` | 3,090,411 |
| T2 self-extracting `archive9` | 96,174,571 |
| T2 total | 99,264,982 |
| Bytes under the July reference | 1,159,690 |

Parent id, `digest(research.hutter_baseline.reference())`: `465a770b7f7fddf09ac4fe9f5d2de2dd9762ff1e8e6355f4b61ee392616fcab9`.

## Why this candidate

Mikkel Sejdelin, 2026-11-28, GPL-3.0. Upstream commit `c604748eddc999f3d733e14050e6b9c0a702de98` on `Sejder/fx2-cmix-T2`, release `v1`. It starts from Vladimir Ivanov's fx2-cmix-T. `CHANGES.md` lists the delta: online output-head adaptation, mixer and table changes, a smaller dictionary and article order, an FX2TFWC5 weight codec, and a packer that keeps peak RSS near 8 GB. `candidates/fx2-cmix-t2/` is that commit with `.git` removed. `diff -rq` against a fresh clone reported no differences. This pull request does not claim the training run or the model changes.

The worker profile `cmix-enwik9-v1` executes `/work/cmix -e enwik9 enwik9.comp` and requires the output file `archive9`. Decompression runs `archive9` and requires `enwik9_uncompressed`. Upstream's run instructions are `cp comp9 cmix && ./cmix -e enwik9 enwik9.comp`. The bytes submitted here are release `comp9`, placed where the worker mounts `cmix`.

Public results that are smaller and still do not fit this worker:

| Candidate | Counted total | Why it was not submitted |
| --- | ---: | --- |
| cmix-wolf P14 | 94,677,221 | Author peak 9.75 GiB (10,468,982,784 bytes), above the 10,000,000,000-byte cgroup. Command is `comp9 -e enwik9 archive9`, not `cmix -e enwik9 enwik9.comp`. |
| Ex-Girlfriend 2.0 | 93,040,255 | About 24.3 GiB and 95 hours. The compressor takes no arguments. |
| cmix-neif 2.0 | 89,346,392 archive, compressor separate | About 9.77 GiB and 49 hours on the author's machine. |
| zmix 1.0 | 99,312,424 | Compress-memory column 9782 is 9,782,000 KiB, 10,016,768,000 bytes, over the 10,000,000,000-byte cap. The total is also 47,442 bytes worse than T2. |
| makimono 1.0, lexth11c | archive only is smaller | Published compress times are 63.5 h and 55.4 h, past the 44 hour research phase. |

Matt Mahoney's Large Text Compression Benchmark, read 2026-11-29, lists T2 as archive 96,174,571, compressor 3,090,411, total 99,264,982, compress 24h, decompress `24h?`, memory column 7900. Note 134 says Mikkel Sejdelin tested on an AMD Ryzen AI 7 350, 32 GB RAM, NixOS, Geekbench 5 single-core 2216. Mahoney writes that he has not verified results submitted by others. The main table leaves decompression blank, which that page treats as ranking pending verification. The memory column is the same one that lists 9681 for fx2-cmix-T-ft8, whose author measured 9,681,988 KiB. Read the same way, 7900 is 7,900,000 KiB, 8,089,600,000 bytes, about 1.9 GB under the cgroup. `CHANGES.md` says peak RSS during compression was 7.9 GB. On the published machine, 86,400 seconds times Geekbench 2216 is 191,462,400, under the verifier's `70,000 * 3600` product. That arithmetic is not a local run. Decompression time and decompression RSS were not published.

## Commands

Date: 2026-11-29. Host: Apple M2 Max, macOS. The codec was not executed. Both release files are packed x86-64 Linux executables (`file` reports a statically linked ELF with no section header). A full encode is the author's 24 hours. qemu on this Mac would miss the worker time cap, and the intake rules say not to run candidate code on a machine that holds credentials.

```sh
gh release download v1 --repo Sejder/fx2-cmix-T2 \
  --dir /tmp/hutter-t2 --pattern HASHES.txt --pattern comp9 --pattern archive9
shasum -a 256 /tmp/hutter-t2/comp9 /tmp/hutter-t2/archive9
stat -f '%N %z' /tmp/hutter-t2/comp9 /tmp/hutter-t2/archive9
file /tmp/hutter-t2/comp9 /tmp/hutter-t2/archive9
git clone --depth 1 https://github.com/Sejder/fx2-cmix-T2.git /tmp/fx2-cmix-T2
git -C /tmp/fx2-cmix-T2 rev-parse HEAD
diff -rq /tmp/fx2-cmix-T2 candidates/fx2-cmix-t2 --exclude .git
python3 -m unittest research.tests.test_t2_candidate cloud.intake.test_collector \
  research.tests.test_hutter_baseline research.tests.test_hutter_workspace
```

## Measurements

Release `HASHES.txt` matched the files downloaded here.

```
a7846ecc41e6a09b865eb3b741de39b8911a90c111c32699cb785cf2cda7e7cd  comp9
8073256d6098491af886961a1d0d0885e73f6690a326910227154728234c427a  archive9
```

Sizes: `comp9` 3090411, `archive9` 96174571. `file`: `ELF 64-bit LSB executable, x86-64, statically linked, no section header` for both. `research.hutter.score` returned 99264982. Delta against `reference()["value"]` was 1159690.

`archive9` was hashed and left in `/tmp/hutter-t2/`. It is not in this repository. The worker has to regenerate it and compare `8073256d6098491af886961a1d0d0885e73f6690a326910227154728234c427a`. Corpus identity expected by upstream and by this repo is SHA-256 `159b85351e5f76e60cbe32e04c677847a9ecba3adc79addab6f4c6c7aa3744bc`, 1,000,000,000 bytes.

The `commit` field in `submissions/artsabintsev.json` is `3d1b934e2dec002286aa3626d33e3805a7e93919`, the commit that contains `artifacts/a7846ecc41e6a09b865eb3b741de39b8911a90c111c32699cb785cf2cda7e7cd` and `candidates/fx2-cmix-t2/`. The manifest commit is a descendant of that commit.
