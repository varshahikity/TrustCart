web: python -m flask --app app init-db && python -m flask --app app bootstrap-admin && gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120
