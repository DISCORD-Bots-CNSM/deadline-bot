FROM python:3.15-slim

# Match the dataset owner (adam_nix / libvirt-qemu) so ./data stays writable
# by the container and editable over SMB.
ARG APP_UID=3000
ARG APP_GID=986

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# "upgrade" pulls in security fixes published since the base image was built
RUN apt-get update && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py deadlines.py ctf.py hangout.py football.py standings.py sysmon.py helpmenu.py banner.py exams.json ./
COPY images/ ./images/

RUN groupadd --gid ${APP_GID} bot \
 && useradd --uid ${APP_UID} --gid ${APP_GID} --no-create-home --shell /usr/sbin/nologin bot \
 && mkdir -p /data && chown ${APP_UID}:${APP_GID} /data

USER bot

CMD ["python", "-u", "bot.py"]
