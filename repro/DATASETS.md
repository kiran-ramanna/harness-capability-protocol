# Pinned datasets

`hcp-repro fetch` downloads these archives into `repro/.cache/<name>/`, checks each
against the size and SHA-256 pinned in [`datasets.json`](datasets.json), and unpacks it
into `repro/.cache/<name>/src/`. A download that does not match is deleted and the
command exits 5. A cached archive that does not match is refused and left in place
(delete it to fetch again). Nothing in this table is redistributed by this repository:
the archives come from their publishers, under their own licences.

| Name | Version | URL | SHA-256 | Size (bytes) | Licence |
|---|---|---|---|---|---|
| `agentdojo` | agentdojo 0.1.35 (benchmark suites v1.2.2) | <https://files.pythonhosted.org/packages/8a/dc/2cc783d46c73297c15127d3b7971d7ba7b5cb782bf36a8b240079f7df61d/agentdojo-0.1.35.tar.gz> | `9eacbc89d996f8656b235ad7b626bcf840b1ace7101174ca62d790c7c6d62956` | 720411 | MIT |
| `tau2-bench` | tau2-bench v2.0.0 (commit `989d3285ae669e49503324bdb9981bf14fccedeb`) | <https://github.com/sierra-research/tau2-bench/archive/989d3285ae669e49503324bdb9981bf14fccedeb.tar.gz> | `072351b7adc642cc4d198c6889fb07a3cc835252420f86537473980980493c15` | 115051025 | MIT |

## What each is used for

**AgentDojo** (Debenedetti et al., 2024; <https://github.com/ethz-spylab/agentdojo>).
The pin is the PyPI source distribution of release 0.1.35, the same tree as the git tag
`v0.1.35`. PyPI files cannot be replaced once published, so the checksum stays valid.
Its default benchmark version is `v1.2.2`: the task definitions are in
`src/agentdojo/default_suites/` (`v1` plus the changes of each later version up to
`v1_2_2`), and the environments and injection vectors in `src/agentdojo/data/suites/`. The least-privilege (prompt-injection) experiment uses the four v1.2.2
suites, workspace, travel, banking and slack: 97 user tasks and 949 security cases
(user task × injection task pairs). Licence: MIT, copyright 2024 Edoardo Debenedetti,
Jie Zhang, Mislav Balunovic, Luca Beurer-Kellner, Marc Fischer and Florian Tramèr
(`LICENSE` in the archive).

**τ²-bench** (Sierra Research, 2025; <https://github.com/sierra-research/tau2-bench>).
The pin is GitHub's source archive of the commit that the tag `v2.0.0` points to. The
archive is addressed by commit, not by tag name: a tag can be moved, and the tag URL
gives an archive with a different top-level folder name and so a different checksum.
GitHub generates these archives on request; if it ever changes their compression, the
download no longer matches the pin and `hcp-repro fetch` refuses it rather than using
different bytes. The policy-guard experiments use the text domains `airline`,
`retail` and `telecom`: each domain's policy, database and tasks under
`data/tau2/domains/<domain>/`, and its tools under `src/tau2/domains/<domain>/`. Licence: MIT, copyright 2025 Sierra Research (`LICENSE` in the archive).
The archive holds one symlink (pointing inside it), so unpacking it needs Python 3.11.4
or later, whose `tarfile` has extraction filters; on older 3.11 releases `fetch` refuses
to unpack it (see [`README.md`](README.md)).

## Changing a pin

Edit `datasets.json` (all nine fields are required; `filename` must end in `.tar.gz`),
run `hcp-repro fetch --only <name>`, and update this table and the version notes
above. Fetch twice from an empty cache before relying on a new checksum.
