FROM node:22-alpine
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY public public
COPY src src
COPY tailwind.config.js .
EXPOSE 3100
CMD ["npm", "start"]
