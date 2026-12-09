FROM apache/airflow:2.10.5

# Remove heavy unused cloud providers so webserver/scheduler boot much faster,
# and install EDETH's Polars + Excel runtime dependencies.
RUN pip uninstall -y \
      apache-airflow-providers-amazon \
      apache-airflow-providers-celery \
      apache-airflow-providers-cncf-kubernetes \
      apache-airflow-providers-elasticsearch \
      apache-airflow-providers-google \
      apache-airflow-providers-grpc \
      apache-airflow-providers-hashicorp \
      apache-airflow-providers-microsoft-azure \
      apache-airflow-providers-openlineage \
      apache-airflow-providers-redis \
      apache-airflow-providers-sendgrid \
      apache-airflow-providers-slack \
      apache-airflow-providers-snowflake \
    && pip install --no-cache-dir polars fastexcel pyarrow python-dotenv
