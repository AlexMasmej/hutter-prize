# Full-corpus infrastructure control

On the trusted Linux x86-64 staging host, compile the fixed repository fixture and record its digest.

```sh
cc -std=c11 -O2 -static -s cloud/intake/smoke_copy.c -o /staging/smoke-copy
sha256sum /staging/smoke-copy
```

Stage the executable and operator-selected research environment on the dedicated verifier. Run as the normal non-root worker account, with the pinned Docker image already present, a size-bounded scratch filesystem, and the canonical enwik9 corpus. Provide the codec digest independently through the job configuration.

```sh
python3 -m cloud.intake.smoke --codec /staging/smoke-copy --codec-sha256 "$CODEC_SHA256" \
  --environment /staging/environment.json --corpus /data/enwik9 --scratch /scratch --out /results/smoke
```

The control writes an uncompressed split archive of exactly 1,000,000,000 bytes, checks that the decoder cannot access the original input or the encoder's temporary marker, and reconstructs the entire file. The host verifies SHA-256, byte equality, and the expected measured size of one billion plus twice the executable size. The command prints the private smoke receipt path. Store it in a dedicated infrastructure prefix. The command uses no submission, GitHub identity, winning record or payout route.
