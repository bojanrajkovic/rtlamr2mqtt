# syntax=docker/dockerfile:1
FROM golang:1.24 AS go-builder

WORKDIR /go/src/app

# Pinned so builds are reproducible: process_manager.py relies on how this
# rtl_tcp version handles SIGTERM. Check that before bumping.
ARG RTL_SDR_VERSION=v2.0.3

# rtlamr v0.9.7 sets the tuner to manual gain at 0 dB when it runs without a
# gain flag. The pinned commit restores automatic gain. Switch to v0.9.8 once
# it's released.
ARG RTLAMR_VERSION=14c9b33c01afe1c8f446d1b1118c0b630c2bdf4d

RUN go install github.com/bemasher/rtlamr@${RTLAMR_VERSION} \
    && apt-get update \
    && apt-get install -y libusb-1.0-0-dev build-essential git cmake \
    && git clone --depth 1 --branch ${RTL_SDR_VERSION} https://git.osmocom.org/rtl-sdr.git \
    && cd rtl-sdr \
    && mkdir build && cd build \
    && cmake .. -DDETACH_KERNEL_DRIVER=ON -DENABLE_ZEROCOPY=ON -Wno-dev \
    && make \
    && make install

FROM python:3.14-slim

ARG BUILD_VERSION
ARG BUILD_ARCH

ENV VIRTUAL_ENV=/opt/venv
RUN python3 -m venv $VIRTUAL_ENV
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

COPY --from=go-builder /usr/local/lib/librtl* /lib/
COPY --from=go-builder /go/bin/rtlamr* /usr/bin/
COPY --from=go-builder /usr/local/bin/rtl* /usr/bin/
COPY requirements.txt /tmp
COPY ./app/ $VIRTUAL_ENV/app/

RUN apt-get update \
    && apt-get install -o Dpkg::Options::="--force-confnew" -y \
      libusb-1.0-0 \
      coreutils \
    && apt-get --purge autoremove -y \
    && apt-get clean \
    && find /var/lib/apt/lists/ -type f -delete \
    && pip install -r /tmp/requirements.txt \
    && rm -rf /usr/share/doc /tmp/requirements.txt

LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.type="addon" \
    io.hass.arch="${BUILD_ARCH}"

STOPSIGNAL SIGTERM

ENTRYPOINT ["python", "/opt/venv/app/rtlamr2mqtt.py"]
