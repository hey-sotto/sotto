# deploy

Deployment variants that differ from the default Mac path.

- [`compose.linux-nvidia.yml`](compose.linux-nvidia.yml): the full in-container GPU stack for a Linux host with an NVIDIA card. Everything, including Ollama, runs in containers. Requires the NVIDIA Container Toolkit.

  ```bash
  docker compose -f deploy/compose.linux-nvidia.yml up
  ```

The default Mac path (host-native Ollama plus containerized non-GPU services) lives
in [`../server/docker-compose.yml`](../server/docker-compose.yml). The best-experience
Mac path is the menu-bar app in [`../mac-app/`](../mac-app/). See
https://sotto.doyled-it.com for the reasoning behind the split.
