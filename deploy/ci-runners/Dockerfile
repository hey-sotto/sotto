# Self-hosted Linux CI runner image for hey-sotto/sotto-ops.
#
# The stock myoung34/github-runner image ships git, curl, jq, and the docker CLI,
# but not lsof, which some CI steps use to probe listening ports (issue #275: an
# under-provisioned runner failed those steps intermittently, only when a job
# happened to schedule onto it). Extend the pinned noble base with the missing
# tools so any runner built from this image is fully provisioned, and a rebuild
# cannot silently drop them again.
#
# The tag is pinned to ubuntu-noble (24.04), not :latest: :latest is a focal
# (20.04) base where actions/setup-python cannot provision Python 3.13 on arm64,
# so a focal runner fails any setup-python job. See compose.yml.
FROM myoung34/github-runner:ubuntu-noble

RUN apt-get update \
    && apt-get install -y --no-install-recommends lsof \
    && rm -rf /var/lib/apt/lists/*
