# Publishing to PyPI

## One-time setup

1. Protect `main` with required pull request reviews and all three CI matrix
   checks. Restrict bypasses and force pushes. Limit creation of release tags
   matching `v*` to release maintainers and block updates and deletion.
2. In GitHub **Settings → Environments**, create `pypi`. Set required reviewers,
   prevent self-review, and select only the `main` branch under deployment
   branches and tags. Add no tag rules.
3. In the PyPI project's **Publishing** settings, add a GitHub Trusted
   Publisher. Use the actual GitHub owner and repository, workflow filename
   `publish.yml`, and environment `pypi`.
4. Remove the `PYPI_API_TOKEN` repository secret and revoke the old token in PyPI.
   Remove any obsolete Trusted Publisher entries for this workflow.

## Release process

Merge the version bump and changelog through the protected branch. Wait for
the **CI** workflow triggered by the push to `main` to succeed on the exact
commit. Create and push a release tag for that commit.

Open **Actions → Publish → Run workflow**, select `main`, and enter the tag.
The workflow checks that the tag commit is an ancestor of the selected
`main` commit and has a successful push CI run on `main`. The
environment reviewer approves the deployment before the publishing job
can request its PyPI credential.
