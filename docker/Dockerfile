# syntax=docker/dockerfile:1
# Two images from one file: `server` (UI, agent loop, API keys) and `sandbox` (Chrome, REPL).

FROM astral/uv:0.11.32 AS uv

FROM python:3.13-slim-trixie AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/usr/local
WORKDIR /src
COPY pyproject.toml uv.lock README.md LICENSE ./


FROM base AS novnc
# The live view. MPL-2.0, which is why it is fetched here and not kept in this repository.
ADD --checksum=sha256:32689f18d6abe96bc6530828a6bd0b9ae33bda07c083a6575ed255b5a8f2e903 \
    https://registry.npmjs.org/@novnc/novnc/-/novnc-1.7.0.tgz /novnc.tgz
RUN mkdir /novnc \
    && tar -xzf /novnc.tgz -C /novnc --strip-components=1 package/core package/vendor package/LICENSE.txt


# Asks Bitwarden for one login at a time. Apache-2.0. There is no build for ARM yet, so the image
# for ARM goes without it.
FROM base AS bitwarden-amd64
ADD --checksum=sha256:a05b35bcc2cb9c87bc32c2ffaf83a1e8f29ac32590e609621f92e8b94d86e368 \
    https://github.com/bitwarden/agent-access/releases/download/v0.11.0/aac-linux-x86_64.tar.gz /aac.tgz
ADD --chmod=644 --checksum=sha256:05ac42df10ae6a3ba4a83e73a015c4c8febeb6650c1a29be8274742c6577a032 \
    https://raw.githubusercontent.com/bitwarden/agent-access/v0.11.0/LICENSE.txt /bitwarden/LICENSE
RUN tar -xzf /aac.tgz -C /bitwarden --no-same-owner aac

FROM base AS bitwarden-arm64
RUN mkdir /bitwarden

FROM bitwarden-${TARGETARCH} AS bitwarden


# The list of ad networks as an extension that Chrome installs from a file, by policy.
FROM base AS extensions
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --inexact --extra server --no-install-project
COPY src/flow/sandbox/lighter lighter
COPY docker/extension.py ./
RUN python extension.py lighter /usr/local/share/flow/extensions


FROM base AS server
LABEL org.opencontainers.image.source="https://github.com/LoganBaird-Levenick/Flow" \
    org.opencontainers.image.description="Flow, an agentic browser: the UI and the agent" \
    org.opencontainers.image.licenses="MIT" \
    io.modelcontextprotocol.server.name="io.github.LoganBaird-Levenick/flow"
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --inexact --extra server --extra voice --no-install-project
COPY src src
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --inexact --extra server --extra voice --no-editable
COPY --from=novnc /novnc /usr/local/lib/python3.13/site-packages/flow/server/static/vendor/novnc

RUN groupadd --gid 10001 flow \
    && useradd --uid 10001 --gid flow --no-create-home --home-dir /data flow \
    && install -d -o flow -g flow -m 0700 /data
COPY --from=bitwarden /bitwarden /opt/bitwarden
ENV FLOW_HOST=0.0.0.0 FLOW_PORT=7860 FLOW_DATA_DIR=/data FLOW_AAC=/opt/bitwarden/aac
USER flow
WORKDIR /data
VOLUME /data
EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --start-interval=1s CMD \
    ["python", "-Ic", "import urllib.request as r; r.urlopen('http://127.0.0.1:7860/healthz', timeout=4)"]
CMD ["flow", "serve"]


FROM base AS sandbox
LABEL org.opencontainers.image.source="https://github.com/LoganBaird-Levenick/Flow" \
    org.opencontainers.image.description="Flow, an agentic browser: Chrome and the Python REPL" \
    org.opencontainers.image.licenses="MIT"
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-dejavu-core fonts-liberation fonts-noto-cjk fonts-noto-color-emoji fonts-noto-core \
        libseccomp2 \
        nftables \
        openbox \
        tigervnc-standalone-server \
        tini \
    && rm -rf /var/lib/apt/lists/*

# Chromium, for when regular Chrome cannot be had. On its own, because it has to be fresh: Docker keeps the result of a step until something in it
# changes, and `./flow update` changes this value.
ARG FLOW_FRESH=
RUN echo "Chromium of ${FLOW_FRESH:-today}" \
    && apt-get update \
    && apt-get install -y --no-install-recommends chromium \
    && rm -rf /var/lib/apt/lists/* \
    # Browser policy is written at start, and the root file system is read-only then.
    && rm -rf /etc/chromium/policies/managed \
    && mkdir -p /etc/chromium/policies /etc/opt/chrome/policies \
    # Each browser is started in a folder with its own policy, and this leads there.
    && ln -s /proc/self/cwd /etc/chromium/policies/managed \
    && ln -s /proc/self/cwd /etc/opt/chrome/policies/managed
COPY --from=extensions /usr/local/share/flow/extensions /usr/local/share/flow/extensions

RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --inexact --extra sandbox --no-install-project
COPY src src
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --inexact --extra sandbox --no-editable
COPY docker/firewall.sh /usr/local/lib/flow/
COPY --chmod=0755 docker/entrypoint.sh /usr/local/bin/flow-sandbox

# browser: a display and Chrome. agent: the REPLs. They share files through `workspace`. There
# is a pair for every browser, so that an agent cannot get at the logins in another one.
# visitors: takes the place of workspace in tasks without logins. They have files of their own,
# and cannot see those of other tasks: /private keeps them out, whoever may read what is in it.
# offline: takes the place of agent if a task may open certain sites only. See the firewall.
# flow: the server's group. It may open the control sockets, and nobody else may.
RUN groupadd --gid 10001 flow \
    && groupadd --gid 1100 workspace \
    && groupadd --gid 1101 visitors \
    && useradd --uid 1001 --groups workspace --no-create-home --home-dir /data/profile browser \
    && useradd --uid 1002 --groups workspace --no-create-home --home-dir /data/browsers/main/home agent \
    && useradd --uid 1500 --no-create-home --home-dir /nonexistent viewer \
    && for n in $(seq 22); do \
        useradd --uid $((1200 + n)) --groups workspace --no-create-home --home-dir "/data/browsers/$n/profile" "browser$n" \
        && useradd --uid $((1300 + n)) --groups workspace --no-create-home --home-dir "/data/browsers/$n/home" "agent$n" \
        && useradd --uid $((1400 + n)) --groups workspace --no-create-home --home-dir "/data/browsers/$n/home" "offline$n" \
        || exit 1; \
    done \
    && install -d -o root -g workspace -m 0750 /private \
    && install -d -o root -g workspace -m 2775 /private/workspace \
    && install -d -o root -g visitors -m 2775 /without-logins \
    && install -d -m 0711 /people \
    && install -d -m 0755 /chrome \
    && ln -s /private/workspace /workspace
ENV FLOW_CONTROL_DIR=/run/flow/control FLOW_POLICY_DIR=/run/flow/policies \
    FLOW_VISITORS_DIR=/without-logins FLOW_PEOPLE_DIR=/people \
    # Regular Chrome comes from Google at the first start, see src/flow/sandbox/chrome.py.
    FLOW_CHROME_DIR=/chrome FLOW_EXTENSIONS_DIR=/usr/local/share/flow/extensions
WORKDIR /
VOLUME /data/profile /data/browsers /without-logins /people /chrome
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --start-interval=1s CMD \
    ["python", "-Im", "flow.sandbox.health"]
ENTRYPOINT ["tini", "--", "flow-sandbox"]


# -- ./flow up --vm ------------------------------------------------------------------------
# The same sandbox as the disk of a small virtual machine, and an image with QEMU that runs it.

FROM base AS kernel
ARG TARGETARCH
RUN apt-get update \
    && apt-get install -y --no-install-recommends initramfs-tools zstd \
    && sed -i 's/^MODULES=.*/MODULES=list/' /etc/initramfs-tools/initramfs.conf \
    && printf '%s\n' virtio_blk erofs >> /etc/initramfs-tools/modules \
    && apt-get install -y --no-install-recommends "linux-image-cloud-$TARGETARCH" \
    && mkdir /machine && mv /boot/vmlinuz-* /machine/kernel && mv /boot/initrd.img-* /machine/initrd


FROM sandbox AS guest
RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 kmod && rm -rf /var/lib/apt/lists/* \
    && printenv | grep -E '^(FLOW_|PATH=|LANG=|PYTHON)' > /usr/local/lib/flow/environment
COPY --from=kernel /usr/lib/modules /usr/lib/modules
COPY --chmod=0755 docker/guest.sh /usr/local/bin/flow-guest


FROM base AS guest-disk
RUN apt-get update && apt-get install -y --no-install-recommends erofs-utils
# These files are Docker's while something runs in an image, and may be missing afterwards.
RUN --mount=from=guest,target=/guest,rw \
    mkdir /machine && cd /guest && mkdir -p proc sys dev run tmp data/profile data/browsers \
    && touch etc/hosts etc/resolv.conf \
    && mkfs.erofs --quiet -zlz4hc,9 -C65536 /machine/root.erofs /guest


FROM base AS sandbox-vm
LABEL org.opencontainers.image.source="https://github.com/LoganBaird-Levenick/Flow" \
    org.opencontainers.image.description="Flow, an agentic browser: the sandbox in a virtual machine" \
    org.opencontainers.image.licenses="MIT"
ARG TARGETARCH
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        e2fsprogs nftables tini "qemu-system-$([ "$TARGETARCH" = arm64 ] && echo arm || echo x86)" \
    && rm -rf /var/lib/apt/lists/*
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --inexact --no-install-project
COPY src src
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --locked --no-dev --inexact --no-editable
RUN groupadd --gid 10001 flow \
    && useradd --uid 10002 --groups flow --no-create-home --home-dir /nonexistent machine \
    && install -d -o machine -g machine -m 0700 /machine
COPY --from=kernel /machine /usr/local/share/flow-machine
COPY --from=guest-disk /machine /usr/local/share/flow-machine
COPY docker/firewall.sh /usr/local/lib/flow/
COPY --chmod=0755 docker/machine.sh /usr/local/bin/flow-machine
ENV FLOW_CONTROL_DIR=/run/flow/control
WORKDIR /
VOLUME /machine
HEALTHCHECK --interval=30s --timeout=10s --start-period=600s --start-interval=1s CMD \
    ["python", "-Im", "flow.sandbox.health"]
ENTRYPOINT ["flow-machine"]
