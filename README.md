# PNP Hutter Prize bounty

A single **10,000,000 PNP** reward for the first verified submission to beat the standing Hutter Prize record on enwik9. Independent of the official cash prize. The July 2026 reference scores **100,424,672 bytes** including the compressor and self-extracting archive.

[Challenge and opening status](https://hutterprize.com) · [Official benchmark and rules](https://www.hutter1.net/prize/) · [PNP rewards](https://pnp-research-rewards.vercel.app)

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

## Publishing the PNP winner on Google Cloud

The durable intake queue must adjudicate the first eligible submission in verification order. Once the baseline, environment, and official record at intake are pinned, its trusted service identity creates `pnp-awards/hutter-enwik9-v1/first-verified.json` with a generation-zero precondition in the project evidence bucket. It includes the signed machine `bundle`, its `policy`, the queue-authenticated numeric GitHub ID as a string in `authenticatedGithubId`, the winning submission digest in `firstVerifiedSubmissionId`, and the integer `recordBytesAtSubmission`. A contributor must never have write access to either award object.

Deploy the Python Cloud Storage finalized-object handler `publish_verified_winner` with retries. Configure `HUTTER_POLICY_SHA256` from the approved policy independently of the event. Restrict the publisher identity to reading the decision and reading/creating the winner object. Deny replacement and deletion of either object by the application identities. The handler verifies the independently signed replays and coordinator acceptance, then atomically creates `winner.json`. Identical event retries are harmless. Conflicting winners fail.

The production claim service requires the same policy digest and `HUTTER_GCP_PROVIDER`, the full workload identity provider audience. Bind the production Vercel project identity to read only the winner object. Before opening intake, exercise the complete queue-to-claim handoff with a separate test bucket and identities. Production never issues an award for a baseline replay.
