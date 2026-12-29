FROM docker.io/library/python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV HOME=/state/private TMPDIR=/tmp
WORKDIR /opt
COPY server.tar.gz /tmp/server.tar.gz
RUN mkdir -p /opt/shiwen && tar -xzf /tmp/server.tar.gz -C /opt/shiwen --strip-components=1 \
    && rm /tmp/server.tar.gz && install -d -m 0700 -o 65532 -g 65532 /state/private
COPY runner.py /opt/runner.py
RUN chmod 0444 /opt/runner.py
USER 65532:65532
HEALTHCHECK --interval=30s --timeout=8s --start-period=30s --retries=3 \
    CMD ["python3.12", "-I", "-B", "/opt/runner.py", "health"]
ENTRYPOINT ["python3.12", "-I", "-B", "/opt/runner.py"]
CMD ["serve"]
