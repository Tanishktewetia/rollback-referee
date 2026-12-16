# Build the static dashboard, then serve it with unprivileged nginx. nginx also
# forwards /v1 to the API, so the browser talks to one origin and no CORS is needed.
FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
# Supabase settings are public by design (the anon key is meant for browsers);
# leave them empty for the local dev sign-in.
ARG VITE_SUPABASE_URL=""
ARG VITE_SUPABASE_ANON_KEY=""
ARG VITE_API_URL=""
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.29-alpine
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
ENV API_UPSTREAM=http://api:8080
# The image's own entrypoint reads the nameservers from /etc/resolv.conf into
# NGINX_LOCAL_RESOLVERS, which the template's resolver directive uses.
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
# The base image already runs as nginx (uid 101); say so for scanners and reviewers.
USER 101
EXPOSE 8080
