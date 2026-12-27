FROM node:22-alpine AS client
WORKDIR /build
RUN npm install --ignore-scripts jssip@3.10.1 esbuild@0.25.12 && ./node_modules/.bin/esbuild node_modules/jssip/lib-es5/JsSIP.js --bundle --platform=browser --global-name=JsSIP --outfile=jssip.js

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/sal-chat
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY public ./public
COPY --from=client /build/jssip.js ./public/jssip.js
EXPOSE 80 8000
CMD ["python", "-m", "app.main"]
