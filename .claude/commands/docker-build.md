Run a Docker build for the given mode. Usage: `/docker-build-and-deploy [dev|prod] [--force] [--skip-tests]`

The `mode` argument is required (`dev` or `prod`). All other flags are optional:
- `--force` — skips the "image already exists" registry check
- `--skip-tests` — skips the test stage during the Docker build

**What the script does:**
1. Authenticate to Azure and obtain a PyPI feed token
2. Resolve the version from `app.get_version()`
3. **prod only**: Build a Python wheel and publish it to the `stereologic` PyPI feed via `twine`
4. Check that the image tag does not already exist in the registry — skipped when `--force` is passed
5. Build the Docker image via `docker buildx bake <mode>`
6. Push the image:
   - `dev` → `containerregistrysl.azurecr.io/stereologic/screen-naming:<version>-dev`
   - `prod` → `containerregistrysl.azurecr.io/stereologic/screen-naming:<version>`

Detect the current shell environment and run the appropriate script:
- bash/WSL/Linux: `bash ./docker-build-and-deploy.sh <mode> [--force] [--skip-tests]`
- PowerShell/Windows: `./docker-build-and-deploy.ps1 <mode> [--force] [--skip-tests]`

Include each flag in the command only when the user passed it.
