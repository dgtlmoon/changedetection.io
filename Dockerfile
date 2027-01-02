# pip dependencies install stage

ARG PYTHON_VERSION=3.13

FROM python:${PYTHON_VERSION}-slim-trixie AS builder

# See `cryptography` pin comment in requirements.txt

RUN apt-get update && apt-get install -y --no-install-recommends \
    g++ \
    gcc \
    libc-dev \
    libffi-dev \
    libjpeg-dev \
    libssl-dev \
    libxslt-dev \
    make \
    patch \
    pkg-config \
    zlib1g-dev

RUN mkdir /install
WORKDIR /install

COPY requirements.txt /requirements.txt

# uv resolves and downloads in parallel, pip did ~170 serial index round-trips (~130s cold on amd64).
# Installed via pip rather than the ghcr.io/astral-sh/uv image because that image doesn't cover arm/v7.
RUN pip install --no-cache-dir uv~=0.9
# UV_LINK_MODE=copy: the cache mount is a different filesystem from /dependencies, hardlinking would fail
# UV_COMPILE_BYTECODE=1: pip writes .pyc at install time and uv doesn't, otherwise every container pays at startup
# UV_HTTP_RETRIES: piwheels.org drops connections now and then, the default of 3 retries was not enough
ENV UV_CACHE_DIR=/tmp/uv-cache \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_HTTP_RETRIES=10 \
    UV_PYTHON=/usr/local/bin/python3
# Help Rust find OpenSSL for cryptography package compilation on ARM
ENV PKG_CONFIG_PATH="/usr/lib/pkgconfig:/usr/lib/arm-linux-gnueabihf/pkgconfig:/usr/lib/aarch64-linux-gnu/pkgconfig"
ENV PKG_CONFIG_ALLOW_SYSTEM_CFLAGS=1
ENV OPENSSL_DIR="/usr"
ENV OPENSSL_LIB_DIR="/usr/lib/arm-linux-gnueabihf"
ENV OPENSSL_INCLUDE_DIR="/usr/include/openssl"
# Additional environment variables for cryptography Rust build
ENV CRYPTOGRAPHY_DONT_BUILD_RUST=1

# Changing this re-resolves the unpinned requirements without invalidating the apt layers above (CI passes the date)
ARG DEPS_REFRESH_DATE=''
ARG TARGETPLATFORM

# --only-binary litellm: never compile litellm's Rust extension from the sdist. Under QEMU that takes
# hours and then fails, this makes a platform without a wheel fail in seconds instead (see requirements.txt)
# piwheels / ARM-software only carry ARM wheels, on amd64 they're just an extra lookup per package.
# piwheels is 32-bit only (armv6/armv7), so arm64 doesn't ask it either.
# --excludes: a skin in requirements.txt depends on changedetection.io itself (see there). The app is
# copied into the image further down, not installed from PyPI: without this the last release of it
# would be installed here as well, and its pinned requirements would have to agree with this file's.
# unsafe-best-match keeps pip's behaviour of picking the best version across all indexes,
# uv's default is to stop at the first index that has the package at all.
RUN --mount=type=cache,id=uv,sharing=locked,target=/tmp/uv-cache \
  case "$TARGETPLATFORM" in \
    linux/arm64*) EXTRA_INDEXES="--extra-index-url https://pypi.anaconda.org/ARM-software/simple" ;; \
    linux/arm*) EXTRA_INDEXES="--extra-index-url https://www.piwheels.org/simple --extra-index-url https://pypi.anaconda.org/ARM-software/simple" ;; \
    *) EXTRA_INDEXES="" ;; \
  esac && \
  echo 'changedetection.io' > /tmp/uv-excludes.txt && \
  uv pip install \
  --index-strategy unsafe-best-match \
  $EXTRA_INDEXES \
  --only-binary litellm \
  --excludes /tmp/uv-excludes.txt \
  --target=/dependencies \
  -r /requirements.txt

# Playwright is an alternative to Selenium
# Excluded this package from requirements.txt to prevent arm/v6 and arm/v7 builds from failing
# https://github.com/dgtlmoon/changedetection.io/pull/1067 also musl/alpine (not supported)
RUN --mount=type=cache,id=uv,sharing=locked,target=/tmp/uv-cache \
  uv pip install \
  --target=/dependencies \
  playwright~=1.56.0 \
  || echo "WARN: Failed to install Playwright. The application can still run, but the Playwright option will be disabled."

# OpenCV is optional for fast image comparison (pixelmatch is the fallback)
# Skip on arm/v7 and arm/v8 where builds take weeks - excluded from requirements.txt
RUN --mount=type=cache,id=uv,sharing=locked,target=/tmp/uv-cache \
  case "$TARGETPLATFORM" in \
    linux/arm/v7|linux/arm/v8) \
      echo "INFO: Skipping OpenCV on $TARGETPLATFORM (build takes too long), using pixelmatch fallback" \
      ;; \
    *) \
      uv pip install \
        --target=/dependencies \
        "opencv-python-headless>=4.8.0.76" \
        || echo "WARN: OpenCV install failed, will use pixelmatch fallback" \
      ;; \
  esac


# Final image stage
FROM python:${PYTHON_VERSION}-slim-trixie
LABEL org.opencontainers.image.source="https://github.com/dgtlmoon/changedetection.io"
LABEL org.opencontainers.image.url="https://changedetection.io"
LABEL org.opencontainers.image.documentation="https://changedetection.io/tutorials"
LABEL org.opencontainers.image.title="changedetection.io"
LABEL org.opencontainers.image.description="Self-hosted web page change monitoring and notification service"
LABEL org.opencontainers.image.licenses="Apache-2.0"
LABEL org.opencontainers.image.vendor="changedetection.io"

RUN apt-get update && apt-get install -y --no-install-recommends \
    libxslt1.1 \
    # For presenting price amounts correctly in the restock/price detection overview
    locales \
    # For pdftohtml
    poppler-utils \
    # favicon type detection and other uses
    file \
    zlib1g \
    # OpenCV dependencies for image processing
    libglib2.0-0t64 \
    libsm6 \
    libxext6 \
    libxrender-dev \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Actually generate the locales. Installing the `locales` package above only
# ships /etc/locale.gen - it does not build any locale, so the image had just
# C, C.utf8 and POSIX. That made the `ENV LC_ALL=en_US.UTF-8` below unsatisfiable:
# locale.setlocale() in flask_app.py failed, fell back to C, and the
# format_number_locale / format_int_locale Jinja filters silently lost their
# thousands separators - 1234567.89 rendered as "1234567.89" rather than
# "1,234,567.89" in the restock/price overview, which is the very thing the
# `locales` package was added for.
#
# More than en_US is generated so that operators can override LC_ALL / LANG and
# get formatting for their own region (de_DE gives 1.234.567,89, fr_FR gives
# 1 234 567,89). Costs ~21MB and ~16s of build time.
#
# This list mirrors the UI translations in changedetectionio/translations - one
# glibc locale per language we ship a translation for, so any language a user
# can pick in the UI also has a working locale. Keep the two in sync when adding
# a translation. The territory for each bare language code comes from CLDR's
# likely-subtags (cs -> cs_CZ, ja -> ja_JP, ko -> ko_KR, uk -> uk_UA, zh ->
# zh_CN, zh_Hant_TW -> zh_TW), NOT from uppercasing the language code.
RUN for l in cs_CZ de_DE en_GB en_US es_ES fr_FR id_ID it_IT ja_JP ko_KR \
             pl_PL pt_BR ru_RU tr_TR uk_UA zh_CN zh_TW; do \
      sed -i "s/^# *${l}.UTF-8 UTF-8/${l}.UTF-8 UTF-8/" /etc/locale.gen; \
    done \
    && locale-gen


# https://stackoverflow.com/questions/58701233/docker-logs-erroneously-appears-empty-until-container-stops
ENV PYTHONUNBUFFERED=1

RUN [ ! -d "/datastore" ] && mkdir /datastore

# Re #80, sets SECLEVEL=1 in openssl.conf to allow monitoring sites with weak/old cipher suites
RUN sed -i 's/^CipherString = .*/CipherString = DEFAULT@SECLEVEL=1/' /etc/ssl/openssl.cnf

# Copy modules over to the final image and add their dir to PYTHONPATH
COPY --from=builder /dependencies /usr/local
ENV PYTHONPATH=/usr/local

EXPOSE 5000

# The actual flask app module
COPY changedetectionio /app/changedetectionio

# Compile translation files for i18n support
RUN pybabel compile -d /app/changedetectionio/translations

# Also for OpenAPI validation wrapper - needs the YML
RUN [ ! -d "/app/docs" ] && mkdir /app/docs
COPY docs/api-spec.yaml /app/docs/api-spec.yaml

# Starting wrapper
COPY changedetection.py /app/changedetection.py

# The app is copied in above, not pip installed, so pip does not know that it is here: a plugin from
# EXTRA_PACKAGES that depends on "changedetection.io>=x" made pip download a second copy from PyPI.
# This is the app's pip metadata, beside the other packages (pip looks in PYTHONPATH, not in /app).
# A plugin that asks for a newer app than this image still gets a copy from PyPI, the one in /app is what runs.
RUN CDIO_VERSION=$(sed -n "s/^__version__ = '\(.*\)'.*/\1/p" /app/changedetectionio/__init__.py) && \
    [ -n "$CDIO_VERSION" ] && \
    mkdir "/usr/local/changedetection_io-${CDIO_VERSION}.dist-info" && \
    printf 'Metadata-Version: 2.1\nName: changedetection.io\nVersion: %s\n' "$CDIO_VERSION" > "/usr/local/changedetection_io-${CDIO_VERSION}.dist-info/METADATA" && \
    echo docker-image > "/usr/local/changedetection_io-${CDIO_VERSION}.dist-info/INSTALLER"

# Github Action test purpose(test-only.yml).
# On production, it is effectively LOGGER_LEVEL=''.
ARG LOGGER_LEVEL=''
ENV LOGGER_LEVEL="$LOGGER_LEVEL"

# Default
ENV LC_ALL=en_US.UTF-8

WORKDIR /app

# Copy and set up entrypoint script for installing extra packages
COPY docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh

# Set entrypoint to handle EXTRA_PACKAGES env var
ENTRYPOINT ["/docker-entrypoint.sh"]

# Default command (can be overridden in docker-compose.yml)
CMD ["python", "./changedetection.py", "-d", "/datastore"]


