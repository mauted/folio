FROM python:3.12-alpine
RUN apk add --no-cache tesseract-ocr tesseract-ocr-data-eng \
    && pip install --no-cache-dir pypdf==6.17.0 pypdfium2==4.30.0 && adduser -D -u 1000 folio \
    && mkdir -p /cache /state && chown folio:folio /cache /state
COPY library.py /usr/local/bin/folio-library
USER folio
EXPOSE 8080
CMD ["python3", "-u", "/usr/local/bin/folio-library"]
