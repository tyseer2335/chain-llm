# prima-node: CPU build of prima.cpp for one node of a distributed ring.
#
# One image serves every rank (HiGHS is linked everywhere, so any node can be rank 0).
# Built without -march/-mcpu=native so the same image runs on CI runners, Graviton and
# Apple Silicon (arm64), or any AVX2-capable x86 machine (amd64).
#
#   docker build -f .devops/prima-node.Dockerfile -t prima-node .

ARG UBUNTU_VERSION=24.04

FROM ubuntu:${UBUNTU_VERSION} AS build

ARG HIGHS_VERSION=v1.11.0
ARG TARGETARCH

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential cmake git ca-certificates libzmq3-dev && \
    rm -rf /var/lib/apt/lists/*

# HiGHS (ILP solver used by the Halda scheduler) is not packaged for Ubuntu
RUN git clone --depth 1 --branch ${HIGHS_VERSION} https://github.com/ERGO-Code/HiGHS.git /tmp/highs && \
    cmake -S /tmp/highs -B /tmp/highs/build -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF && \
    cmake --build /tmp/highs/build -j"$(nproc)" && \
    cmake --install /tmp/highs/build && \
    ldconfig && rm -rf /tmp/highs && \
    mkdir /highs-lib && cp -a /usr/local/lib/libhighs* /highs-lib/

WORKDIR /src
COPY . .

# Portable CPU baselines instead of -march/-mcpu=native:
#   arm64: Graviton2+ / Apple M1+ (dotprod + fp16)
#   amd64: x86-64-v3 (AVX2, FMA, F16C)
RUN case "${TARGETARCH:-$(dpkg --print-architecture)}" in \
        arm64) ARCH_FLAGS="-march=armv8.2-a+dotprod+fp16" ;; \
        amd64) ARCH_FLAGS="-march=x86-64-v3" ;; \
        *) echo "unsupported arch: ${TARGETARCH}" >&2; exit 1 ;; \
    esac && \
    make -j"$(nproc)" USE_HIGHS=1 GGML_NO_NATIVE=1 \
        CFLAGS="${ARCH_FLAGS}" CXXFLAGS="${ARCH_FLAGS}" \
        llama-cli llama-server profile-tool

FROM ubuntu:${UBUNTU_VERSION} AS runtime

# fio: disk-speed probe used by the device profiler
# iproute2: tc netem for network emulation (needs --cap-add NET_ADMIN)
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libzmq5 libgomp1 fio iproute2 curl ca-certificates && \
    rm -rf /var/lib/apt/lists/*

# Copy the directory (not a glob) so the .so symlinks survive
COPY --from=build /highs-lib/ /usr/local/lib/
RUN ldconfig

WORKDIR /opt/prima
COPY --from=build /src/llama-cli /src/llama-server /src/profile-tool ./
COPY infra/node/ ./node/
# The data pipeline runs on node 0 with the host's python3 (see pipeline/run.sh)
COPY pipeline/ ./pipeline/

ENV PATH="/opt/prima:${PATH}" \
    LC_ALL=C.utf8

ENTRYPOINT ["/opt/prima/node/start-ring.sh"]
