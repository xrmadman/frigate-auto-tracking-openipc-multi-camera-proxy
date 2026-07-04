# Frigate Auto Tracking OpenIPC Multi-Camera Proxy

Dockerized ONVIF/PTZ proxy for using OpenIPC GPIO PTZ cameras with Frigate auto tracking.

The proxy can expose multiple cameras on separate ports, translate Frigate ONVIF PTZ commands into camera-side `gpio-motors` commands, support parking presets, trigger homing calibration, and use environment-variable based camera configuration.

## Contents

```text
camproxy-docker/
  app.py
  Dockerfile
  docker-compose.yml
  .env.example
  install-local.sh
  data/
    cameras.yaml.example
```

## Install

From `camproxy-docker`:

```sh
chmod +x install-local.sh
./install-local.sh
```

Edit `.env`, then start:

```sh
docker compose up -d --build
```

Check one proxy port:

```sh
curl http://127.0.0.1:8999/health
```

## Configuration

Start from:

- `.env.example`
- `data/cameras.yaml.example`

`data/cameras.yaml` supports `${ENV_VAR}` placeholders, so common camera addresses, ports, credentials, and movement tuning values can live in `.env`.

Do not commit real `.env` files or camera passwords.

## License

MIT License. See `LICENSE`.
