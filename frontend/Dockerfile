# Build stage
FROM node:22.12-alpine AS build

ARG VITE_API_BASE_URL=http://localhost:8000
ARG VITE_DEMO_API_BASE_URL=http://localhost:8001
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL \
    VITE_DEMO_API_BASE_URL=$VITE_DEMO_API_BASE_URL

WORKDIR /app

RUN corepack enable && corepack prepare pnpm@9.15.2 --activate

COPY package.json pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile

COPY tsconfig.json tsconfig.app.json tsconfig.node.json vite.config.ts index.html ./
COPY src ./src

RUN pnpm run build

# Serve stage
FROM nginx:1.27-alpine
COPY --from=build /app/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
