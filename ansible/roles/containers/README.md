# containers

Docker container deployment role.

## Description

This role manages Docker Compose stacks from the `config/docker/` directory. It copies compose files to the target host and manages container lifecycle.

## Tasks

- Copies Docker Compose files to `/containers/<name>/`
- Manages container state (up, down, destroyed)
- Removes images no container uses
- Updates the images of stacks that are `up`
- Restarts a stack whose configuration files changed

Every file in a stack's directory is rendered as a template on the way to the host, so a stack's own configuration can be generated rather than committed as fixed content. A file whose Jinja is structural, rather than a value inside an otherwise well-formed document, carries a `.j2` suffix that is stripped on render; this keeps the repository's linters from parsing it as the format it will eventually become.

Because `docker compose up -d` only recreates a container when the compose file itself changes, a stack whose configuration changed but whose compose file did not would otherwise keep serving what it read at startup. The role tracks which stacks had files change and restarts those, so the running container and the config on disk cannot disagree.

## Requirements

- Docker installed on target host
- Docker Compose files in `config/docker/<name>/docker-compose.yaml`

## Variables

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `containers` | ✅ | - | List of containers to manage |

### Container Definition

```yaml
containers:
  - name: homepage       # Must match folder name in config/docker/
    state: up            # up, down, or destroyed
```

### Container States

| State | Description |
|-------|-------------|
| `up` | Container is started/running |
| `down` | Containers and networks removed; files and volumes kept |
| `destroyed` | As `down`, and `/containers/<name>/` removed; volumes kept |

Named volumes are never deleted, because they hold the stack's data. See [docker stacks](../../../docs/reference/docker-stacks.md#lifecycle-states) for removing them.

## Dependencies

- `base`
- `docker`

## Example Usage

```yaml
ansible:
  roles:
    - base
    - docker
    - role: containers
      vars:
        containers:
          - name: homepage
            state: up
          - name: homarr
            state: up
          - name: uptime-kuma
            state: down
```

## Directory Structure

```
/containers/
├── homepage/
│   └── docker-compose.yaml
├── homarr/
│   └── docker-compose.yaml
└── uptime-kuma/
    └── docker-compose.yaml
```

## Notes

- Container compose files must exist in `config/docker/<name>/` before running this role
- Each run pulls newer images for stacks that are `up`, except images pinned by digest
- Each run first removes every image no container uses, including images that did not come from a stack. The version a run replaces therefore stays on the host until the next run
- A stack that is `down` loses its image, and downloads it again when it is next `up`
