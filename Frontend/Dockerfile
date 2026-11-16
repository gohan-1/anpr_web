# The web app in Docker: build it with Node, then serve the built files with nginx.
# nginx also forwards /api, /admin and /static to the django-api container, so the browser
# talks to ONE address (http://127.0.0.1:8080), exactly like `npm run dev` does in development.

# ---- 1. build (only this stage has Node; the final image is just nginx + static files)
FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# ---- 2. serve
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
