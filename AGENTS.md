# AGENTS.md

MANDATORY before any git write operation (commit, merge, rebase, cherry-pick,
amend) in a fresh clone or session — run once, it then governs every
subsequent git invocation in that clone:

    git config user.name mgbilby
    git config user.email 21131327+mgbilby@users.noreply.github.com
    git config commit.gpgsign false

Author, committer, and every re-commit produced by merge/rebase must be
mgbilby <21131327+mgbilby@users.noreply.github.com>. Never commit, merge,
or rebase under any other identity. No co-authors, no generated-with
trailers, no Mistral/Vibe identity anywhere.
Use mistral-dev as the sole development branch. Do not create any "vibe/" branches.
After every commit on mistral-dev, keep main in sync: merge main into
mistral-dev when diverged, fast-forward main, and push both
(owner instruction, ongoing).
Do not create any PRs or Issues. Ever.
Do not install or wire identity-enforcement hooks; commits are not gated.
