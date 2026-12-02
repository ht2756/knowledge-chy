FROM pgvector/pgvector:pg16 AS builder

RUN sed -i 's|http://deb.debian.org|http://mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources && \
    apt-get -o Acquire::ForceIPv4=true update && \
    apt-get -o Acquire::ForceIPv4=true install -y --no-install-recommends \
        build-essential \
        cmake \
        git \
        ca-certificates \
        postgresql-server-dev-16 && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /tmp
RUN git clone --depth=1 --recursive https://github.com/jaiminpan/pg_jieba.git /tmp/pg_jieba && \
    mkdir -p /tmp/pg_jieba/build && \
    cd /tmp/pg_jieba/build && \
    cmake -DPostgreSQL_TYPE_INCLUDE_DIR="$(pg_config --includedir-server)" .. && \
    make -j"$(nproc)" && \
    make install DESTDIR=/staging

FROM pgvector/pgvector:pg16

COPY --from=builder /staging/ /

ENV POSTGRES_INITDB_ARGS="--encoding=UTF8 --locale=C.UTF-8"
