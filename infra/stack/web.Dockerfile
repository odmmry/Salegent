FROM nginx:alpine
COPY frontend/dist /usr/share/nginx/html
COPY infra/stack/default.conf /etc/nginx/conf.d/default.conf
