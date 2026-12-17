# Python development environment for book recommendation system
# The official image, pulled through Google's mirror of Docker Hub (GH #286): the same image,
# without depending on Docker Hub's sign-in service from a CI runner.
FROM mirror.gcr.io/library/python:3.11

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Create a non-root user and set up home directory
RUN useradd --create-home appuser

# Set working directory
WORKDIR /app

# Install system dependencies and uv
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/* \
    && curl -LsSf https://astral.sh/uv/0.13.13/install.sh | sh \
    && if [ -f /root/.cargo/bin/uv ]; then ln -sf /root/.cargo/bin/uv /usr/local/bin/uv; fi \
    && if [ -f /root/.local/bin/uv ]; then ln -sf /root/.local/bin/uv /usr/local/bin/uv; fi

# Add both possible uv install locations to PATH
ENV PATH="/root/.cargo/bin:/root/.local/bin:$PATH"

# Install Node.js (LTS) and the Anthropic Claude CLI so the `claude` binary is available for
# api_dependent e2e tests. Placed BEFORE the source COPY so this slow layer caches independently of
# code changes. Auth is NOT performed here — the user runs `claude` (one-time login) interactively
# after attaching. (The nodesource setup script runs apt-get update internally.)
# Reference: https://docs.anthropic.com/en/docs/claude-code/setup
RUN curl -fsSL https://deb.nodesource.com/setup_lts.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g @anthropic-ai/claude-code \
    && rm -rf /var/lib/apt/lists/*

# Copy only the dependency manifests first so the heavy dependency layer stays cached.
COPY pyproject.toml uv.lock ./

# Install exactly the committed lock (ADR-066) — the same set CI and the prod image use.
# Exported to a hash-pinned requirements file and installed into the SYSTEM interpreter
# rather than `uv sync`ed into /app/.venv: docker-compose bind-mounts the workspace over
# /app, which would hide a venv created there. --locked fails the build on a stale lock.
RUN uv export --locked --extra dev --extra claude --no-emit-project -o /tmp/requirements.lock.txt \
    && uv pip install --system --require-hashes -r /tmp/requirements.lock.txt

# Copy the rest of the application.
COPY . .

# Register the project itself (editable, so the bind-mounted source is live).
# --no-deps: everything it needs is already installed from the lock above.
RUN uv pip install --system --no-deps -e .

# Install and configure en_US.UTF-8 locale
RUN apt-get update && apt-get install -y locales \
    && echo "en_US.UTF-8 UTF-8" > /etc/locale.gen \
    && locale-gen
ENV LANG=en_US.UTF-8
ENV LANGUAGE=en_US:en
ENV LC_ALL=en_US.UTF-8

# add appuser to sudoers with no password
RUN apt-get update && apt-get install -y sudo \
    && usermod -aG sudo appuser \
    && echo "appuser ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers

# Switch to non-root user
USER appuser

# Default command
CMD ["python", "--version"]
