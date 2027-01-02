FROM debian:13
ARG QA_UID
RUN apt-get -qq update && DEBIAN_FRONTEND=noninteractive apt-get -yqq --no-install-recommends \
    -o Acquire::Retries=3 install passwd python3 python3-docx python3-dbus python3-gi python3-pytest \
    systemd dbus-daemon nodejs libreoffice-writer fonts-noto-cjk fonts-dejavu-core && \
    useradd -m -u "$QA_UID" mingflow && \
    ln -s /repo/apps/ming-browser/ming-browserctl /usr/bin/ming-browserctl && \
    printf '%s\n' '#!/bin/sh' 'export PYTHONPATH=/repo/apps/papyrus' 'exec /usr/bin/python3 -P -B -m workbench "$@"' > /usr/bin/papyrus-workbench && \
    printf '%s\n' '#!/bin/sh' 'exec /usr/bin/node /repo/tools/qa/workflow27/desktop.mjs "$@"' > /usr/bin/ming-tea && \
    chmod 755 /usr/bin/papyrus-workbench /usr/bin/ming-tea
USER mingflow
WORKDIR /repo
CMD ["/bin/bash","tools/qa/workflow27/run","guest"]
