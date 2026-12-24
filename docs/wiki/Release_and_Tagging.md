# Release and Tagging

## Version numbers

- `1.x.Y`: fixes, nothing that a user has to change
- `1.X.0`: new functions, or a changed behavior that is listed under "Upgrade notes"
- `X.0.0`: programs written for the version before no longer work

## Steps

1. Put the version into `flamehaven_filesearch/__init__.py`, `pyproject.toml`, `Dockerfile` and the six pages in `frontend/dashboard/`.
2. Rename `[Unreleased]` in `CHANGELOG.md` to the version and the date.
3. Run `python benchmarks/run.py tests`, `attacks`, `accuracy` and `dogfood`. If numbers changed, update [Benchmarks](Benchmarks.md).
4. Correct every page in `docs/` that describes something that changed.
5. Commit, push, and wait for the checks on GitHub.
6. Tag the commit and push the tag:

   ```bash
   git tag -a v1.7.0 -m "v1.7.0"
   git push origin v1.7.0
   ```

7. Publish a release for the tag on GitHub. **This uploads the package to PyPI** (`.github/workflows/publish.yml`), and a version on PyPI cannot be replaced. A pushed tag or a draft uploads nothing.

Never move a published tag.
