FROM debian:13
ARG QA_UID
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=3 install -yqq --no-install-recommends \
    libreoffice-writer libreoffice-calc libreoffice-impress libreoffice-gtk3 libreoffice-l10n-zh-cn \
    python3-uno okular poppler-utils qpdf tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim \
    fonts-noto-cjk fonts-dejavu-core python3 python3-gi python3-gi-cairo gir1.2-gtk-3.0 xvfb xauth dbus-x11 \
    python3-pil python3-docx python3-openpyxl python3-reportlab python3-pypdf python3-lxml python3-xlsxwriter python3-typing-extensions \
    gir1.2-poppler-0.18 librsvg2-common adwaita-icon-theme openbox imagemagick xdotool x11-utils procps ca-certificates curl unzip passwd && \
    curl --fail --silent --show-error -L --retry 3 'https://files.pythonhosted.org/packages/d9/4f/00be2196329ebbff56ce564aa94efb0fbc828d00de250b1980de1a34ab49/python_pptx-1.0.2-py3-none-any.whl' -o /tmp/pptx.whl && \
    echo '160838e0b8565a8b1f67947675886e9fea18aa5e795db7ae531606d68e785cba  /tmp/pptx.whl' | sha256sum -c - && \
    mkdir -p /usr/share/ming-papyrus/vendor && unzip -qq /tmp/pptx.whl -d /usr/share/ming-papyrus/vendor && useradd -u "$QA_UID" -m -s /bin/bash mingwriter
USER mingwriter
ENV MING_PAPYRUS_DISPOSABLE=1 PYTHONPATH=/apps/papyrus
CMD ["/bin/bash","/test/run","/evidence/office"]
