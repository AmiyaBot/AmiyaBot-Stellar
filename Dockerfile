# ============================================================================
# AmiyaBot-Stellar —— 多阶段构建（builder 装依赖，runtime 只带 venv）
#
#   make up    # 构建 + 启动；构建后清悬空镜像
#
# 约定：
# - 依赖用 `python -m pip` 安装（jieba 等是 sdist，需要编译器）；
# - 镜像内**不含** config.yaml（见 .dockerignore）——它含凭据，只能运行时挂载；
# - config.yaml.example（空模板）会进镜像，容器里可直接对照字段。
# ============================================================================

FROM python:3.13-slim AS builder

# 国内网络构建时可覆盖：docker compose build --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple
ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DEFAULT_TIMEOUT=120

# 少数依赖是 sdist（jieba 等），需要编译器
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY pyproject.toml README.md ./

# 先单独装依赖：这一层只在 pyproject 变化时重建，改代码不触发重装
RUN python -m venv /opt/venv \
 && /opt/venv/bin/python -m pip install --upgrade pip setuptools wheel \
 && /opt/venv/bin/python -c "import tomllib; print('\n'.join(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))" > /tmp/requirements.txt \
 && /opt/venv/bin/python -m pip install --index-url "${PIP_INDEX_URL}" -r /tmp/requirements.txt

COPY src ./src
# --no-build-isolation：setuptools 已装好，改代码重建不再去网上拉构建依赖
RUN /opt/venv/bin/python -m pip install --no-build-isolation --no-deps .


FROM python:3.13-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    TZ=Asia/Shanghai \
    LANG=C.UTF-8

RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime \
 && echo "${TZ}" > /etc/timezone

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
# 镜像里**不带** config.yaml：配置（含 MCP 地址与凭据）由 volume 挂载，不内置任何地址
# data/ 放运行期数据；先建好目录，命名卷才会继承 stellar 用户的属主
RUN mkdir -p /app/logs /app/resource /app/data

# 框架媒体服务默认只绑容器内 127.0.0.1:8086；这里只是声明，默认不映射到宿主机
EXPOSE 8086

# 非 root 运行；/app/logs、/app/resource、/app/data 由 compose 的命名卷挂载（卷会继承这里的属主）
RUN useradd --create-home --uid 10001 stellar \
 && chown -R stellar:stellar /app
USER stellar

CMD ["stellar"]
