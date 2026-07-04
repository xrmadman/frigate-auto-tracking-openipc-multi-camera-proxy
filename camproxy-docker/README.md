# Camproxy Docker Package

This package runs the ONVIF/PTZ proxy used between Frigate and the OpenIPC
cameras. It includes the current proxy app, Dockerfile, compose file, and a
documented camera config template.

## Files

- `app.py`: camproxy application.
- `Dockerfile`: builds the Python container.
- `docker-compose.yml`: runs camproxy with host networking.
- `.env.example`: camera IPs, proxy ports, shared credentials, and tuning values.
- `data/cameras.yaml.example`: documented camera config using `${ENV_VAR}` values.
- `install-local.sh`: creates `.env` and `data/cameras.yaml` from the examples.

## Install On Another Docker Host

```sh
chmod +x install-local.sh
./install-local.sh
```

Then edit `.env` for the new host/camera IPs and ports.

Start the proxy:

```sh
docker compose up -d --build
```

Check a camera proxy:

```sh
curl http://127.0.0.1:8999/health
```

## Configuration Notes

Most day-to-day changes should go in `.env`:

- `PROXY_IP`: IP address Frigate uses to reach this Docker host.
- `*_IP`: camera IP addresses.
- `*_PORT`: local ports exposed by camproxy for each camera.
- `TRACK_*`: Frigate tracking movement tuning.
- `PARK_*`: parking/absolute movement chunk tuning.
- `DEFAULT_SPEED`: speed number sent to `/usr/bin/gpio-motors`.

Use `data/cameras.yaml` for per-camera exceptions such as disabling a camera,
changing limits, or setting `invert_pan`/`invert_tilt`. Prefer fixing motor
direction in the camera's `/etc/gpio-motors.conf` with `pan_motor_invert` and
`tilt_motor_invert`; leave proxy inversion off unless you are testing.
