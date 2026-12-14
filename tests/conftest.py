"""测试环境变量：必须在 import app.* 之前设置，避免依赖真实数据库。"""

import os

os.environ.setdefault("GAMS_ENV", "test")
os.environ.setdefault("GAMS_DB_URL", "mysql+asyncmy://t:t@127.0.0.1:3306/gams_test")
os.environ.setdefault("GAMS_DB_URL_MIGRATION", "mysql+asyncmy://t:t@127.0.0.1:3306/gams_test")
os.environ.setdefault("GAMS_AUDIT_DB_URL", "mysql+asyncmy://t:t@127.0.0.1:3307/gams_audit_test")
os.environ.setdefault(
    "GAMS_AUDIT_READ_DB_URL", "mysql+asyncmy://r:r@127.0.0.1:3307/gams_audit_test"
)
os.environ.setdefault("GAMS_REDIS_URL", "redis://127.0.0.1:6379/15")
os.environ.setdefault("GAMS_CAS_BASE_URL", "http://cas.local/lyuapServer")
os.environ.setdefault("GAMS_CAS_SERVICE", "http://gams.local/auth/cas/callback")
