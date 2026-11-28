# 0005: The data repo runs a pinned tag of this code

Date: 2026-11-27. Status: accepted.

## Context

The private data repo's workflow checks out this public repo and runs `fetch` and `derive`
on real data twice a day. If it followed `main`, every push here would change what runs on
real data the next time, before anyone had compared the new output with the old.

## Decision

The workflow checks out a tag:

```yaml
ref: ${{ inputs.core_ref || 'v0.2.0' }}
```

Scheduled runs have no inputs and use the fallback tag. A manual run can pass `core_ref` to
try another tag or branch. A release moves the data repo forward in this order:

1. tag the release here;
2. run `scripts/compare_real.py --raw <data repo>/data --ref <previous tag>` on real data,
   which must report the derived output as identical (or explain every difference);
3. trigger the workflow once with `core_ref=<new tag>`;
4. change the input's default and the fallback to the new tag.

`tests/test_cli_contract.py` pins every existing subcommand and option, and the workflow's
own command lines, so a release cannot break them silently.

## Consequences

- `main` can change freely; real data only sees a tagged, compared version.
- Rolling back is changing one tag back.
- A fix reaches the data only after a release, and each release edits the tag in two places
  in the workflow.
