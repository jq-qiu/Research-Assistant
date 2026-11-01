FROM python:3.15-slim
ENV OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
RUN python -m pip install --no-cache-dir --only-binary=:all: numpy==2.5.5 pandas==3.1.2
COPY worker.py /opt/insightagent/worker.py
USER 65534:65534
ENTRYPOINT ["python", "-I", "-B", "/opt/insightagent/worker.py"]
