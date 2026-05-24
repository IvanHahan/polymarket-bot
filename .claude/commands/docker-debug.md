Diagnose Docker build issues for this project.

Usage: /docker-debug $ARGUMENTS

$ARGUMENTS should contain the error output or describe the problem.

Context about this project's Docker setup:
- `Dockerfile` has multi-stage build: base → dev → test → prod
- `docker-bake.hcl` defines targets: dev, test, prod (all inherit "common")
- `docker-build-and-deploy.ps1` / `docker-build-and-deploy.sh` orchestrate: Azure auth → version resolve → optional PyPI publish → Docker bake → push
- Image registry: `containerregistrysl.azurecr.io/stereologic/screen-naming`
- Private pip packages from Azure DevOps feed (requires PIP_REPOSITORY_TOKEN secret)
- Tokenizer pre-downloaded at build time (Qwen3-VL-8B-Instruct)
- Tests run inside Docker via `docker buildx bake test`

Common issues to check:
1. Docker Desktop not running (pipe error)
2. Azure login expired (token errors)
3. ACR login needed (`az acr login --name containerregistrysl`)
4. Version already exists in registry (use `--force`)
5. PIP_REPOSITORY_TOKEN not set (private package install fails)
6. BuildKit not enabled (bake requires it)
7. Test failures in Docker but not locally (env var differences — check conftest.py stubs)

Analyze the provided error and give specific resolution steps.
