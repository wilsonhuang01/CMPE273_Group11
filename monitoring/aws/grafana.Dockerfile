# Grafana for AWS: the image pinned in compose.yaml plus the data-source plugins it would
# otherwise download at startup (Grafana 13 no longer bundles Prometheus). The private
# subnets have no internet route, so `./project release mirror-monitoring` builds this.
ARG BASE
FROM ${BASE}
ARG PLUGINS
USER root
RUN set -e; for plugin in ${PLUGINS}; do \
      grafana cli --pluginsDir /usr/share/grafana/plugins-offline plugins install \
        "${plugin%@*}" "${plugin#*@}"; \
    done; \
    chown -R root:root /usr/share/grafana/plugins-offline; \
    chmod -R a+rX,go-w /usr/share/grafana/plugins-offline
USER 472
