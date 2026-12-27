FROM node:22-alpine
WORKDIR /app
RUN apk add --no-cache git
COPY package.json ./
RUN npm install --omit=dev
COPY server.js ./
RUN mkdir -p /data/wa-auth
EXPOSE 3001
CMD ["node", "server.js"]
