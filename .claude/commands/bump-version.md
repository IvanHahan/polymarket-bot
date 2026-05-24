Bump the project version and validate consistency.

Usage: /bump-version $ARGUMENTS

$ARGUMENTS should be one of: `patch`, `minor`, `major`, or an explicit version like `1.2.0`.

Steps:
1. Read current version from `pyproject.toml` → `[project] version`
2. Calculate the new version based on $ARGUMENTS (semver rules)
3. Update `pyproject.toml` with the new version
4. Verify version resolution works: `python -c "import app; print(app.get_version())"`
5. List what will be tagged in Docker: `containerregistrysl.azurecr.io/stereologic/screen-naming:<version>`
6. Remind about: git commit, docker-build-and-deploy.ps1 flow, PyPI publishing (prod only)

Do NOT automatically commit or push — just make the file change and report.
