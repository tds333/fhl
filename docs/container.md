# Running fhl in a container

fhl has no sandbox: the model's commands run with your permissions (see the
[security model](security.md)). When you work on a repository you do not trust, or want a task to
run unattended, put the boundary around fhl itself. A container that sees only your project and a home of its
own is the simplest way.

What this gives you: commands can change the project folder you mount and nothing else on your machine. They cannot
read your home directory, SSH keys, cloud credentials or other repositories. What it does not: the container still
reaches the network (it has to, to reach the model), so anything in the mounted folder can be sent out, and whatever
the model writes into the folder is there when you open it on your machine (review it, including `.git/hooks` and
`.git/config`, before running it outside).

## The image

Save this as `Dockerfile` in an empty folder:

```dockerfile
FROM python:3.15-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Built from the source on GitHub; --build-arg FHL_SPEC=<path or URL> picks another
ARG FHL_SPEC=git+https://github.com/tds333/fhl
RUN pip install --no-cache-dir "$FHL_SPEC"

# fhl's own config and data (sign-in, sessions, settings) live in a volume, not in your home directory.
ENV FHL_CONFIG_HOME=/fhl-home/config FHL_DATA_HOME=/fhl-home/data FHL_CACHE_HOME=/fhl-home/cache
RUN mkdir -p /fhl-home/config /fhl-home/data /fhl-home/cache /work \
 && chmod 777 /fhl-home /fhl-home/config /fhl-home/data /fhl-home/cache /work
WORKDIR /work
ENTRYPOINT ["fhl"]
```

Add what your projects need to build and test (`nodejs`, `build-essential`, ...) to the `apt-get install` line, so
the model does not have to install it on every run.

```bash
docker build -t fhl .
```

## Signing in

**With an API key:** sign in once. Enter the key at the prompt. The saved connection and key stay in the
`fhl-home` volume, so use the same volume for later sessions.

```bash
docker run --rm -it -v fhl-home:/fhl-home fhl login openai
```

For Claude, use `login anthropic` instead. If you have saved both connections, use `--provider anthropic`
to start a Claude session without changing the default:

```bash
docker run --rm -it -v "$PWD":/work -v fhl-home:/fhl-home fhl --provider anthropic
```

For a single task without saving a key, pass the environment variable to Docker and the API format to `fhl run`:

```bash
docker run --rm -v "$PWD":/work -e ANTHROPIC_API_KEY fhl run --api-format anthropic "review the changes"
```

**With ChatGPT:** the sign-in returns to a port on 127.0.0.1, which the browser on your machine cannot reach inside a
container. Sign in on your machine into a fhl home kept only for the container, and mount that:

```bash
FHL_CONFIG_HOME=~/.fhl-container/config FHL_DATA_HOME=~/.fhl-container/data \
FHL_CACHE_HOME=~/.fhl-container/cache fhl login chatgpt
docker run --rm -it -v "$PWD":/work -v ~/.fhl-container:/fhl-home fhl
```

Keep that folder for the container only: do not point an ordinary `fhl` session on your machine at it, since
the container can write to its settings (hooks among them).

## Using it

Everything after the image name goes to `fhl`:

```bash
docker run --rm -it -v "$PWD":/work -v fhl-home:/fhl-home fhl          # a session
docker run --rm -it -v "$PWD":/work -v fhl-home:/fhl-home fhl -c       # continue it
docker run --rm -v "$PWD":/work -v fhl-home:/fhl-home fhl run "fix the failing test"
```

The sessions, the folder's trust answer and `/undo` snapshots stay in the `fhl-home` volume between runs.

- **File ownership (Linux).** The container runs as root, so files it creates in the project belong to root. Add
  `--user "$(id -u):$(id -g)" -e HOME=/tmp` to run as you, and use it on every run with that volume: a volume first
  used as root keeps its sessions root's, and a later run as you cannot write there (`docker volume rm
  fhl-home` starts it again).
- **The project looks empty inside (macOS).** Colima and some other runtimes share only your home directory with
  their VM by default, so a project elsewhere (under `/tmp`, another disk) is mounted as an empty folder. Keep the
  project under your home directory, or add the path to the runtime's mounts.
- **Committing and pushing.** The container has no SSH keys or git credentials, so the model can commit but not
  push. Push from your machine after reading what it did.
- **Do not mount** your home directory, `~/.ssh`, `/var/run/docker.sock` or an SSH agent socket into the container:
  each of them hands back what the container takes away.
