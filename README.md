# PNP Hutter Prize bounty

A single **10,000,000 PNP** reward for the first verified submission to beat the standing Hutter Prize record on enwik9. Independent of the official cash prize. The July 2026 reference scores **100,424,672 bytes** including the compressor and self-extracting archive.

[Challenge and opening status](https://pnp-hutter-bounty.vercel.app) · [Official benchmark and rules](https://www.hutter1.net/prize/) · [PNP rewards](https://pnp-research-rewards.vercel.app)

## Help verify the baseline

Start with the July fx2-cmix-T release from the official leaderboard. Document its source revision, build recipe and binary hashes. Reproduce the full compression and restoration on a clean, resource-limited machine. Preserve the execution logs and limits, identify the exact environment and publish an independently reviewable evidence manifest. The earlier Google Cloud verifier uses the same enwik9 benchmark. Its [technical protocol](https://recursiveswarm.tech/docs/research/HUTTER.md) describes packaging, options, machine limits and baseline reproduction. The token and progressive reward terms in that separate project apply only there.

The MIT-licensed replay implementation from RSI Research is included under `research/`. Use `python3 -m research.hutter_baseline prepare reference-inputs` to retrieve and verify the pinned July reference artifacts. Run `python3 -m research.hutter_baseline replay --help` for the isolated replay entry point.

With Python 3.8 or later, audit recovered files locally:

```sh
python3 verify_baseline.py comp9.exe archive9.exe enwik9_uncompressed enwik9
```

The script streams the files, checks the reference archive digest and original corpus identity, and compares the restored bytes. Its JSON reports the observed compressor hash for comparison with the reviewed build. A passing result alone cannot establish who executed the program, its provenance, runtime or resource usage.

Open a **Baseline reproduction** issue with the evidence. Pull requests improving reproducibility, resource accounting or test coverage are welcome. Never include cloud credentials, private keys or private storage links. Do not run candidate code on a machine holding credentials.

## Prize submissions

Research collaboration is open. Prize intake is pending an approved baseline, pinned environment and durable submission queue. Opening an issue or pull request does not enter the prize queue or establish priority. When intake opens, submissions must beat the standing official record at submission, reproduce all 1,000,000,000 original bytes and meet the benchmark resource and packaging rules. A tie does not qualify.
