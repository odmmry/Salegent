-- 首版每位员工对应一个岗位。调岗、停用、退出时递增版本，旧令牌随即失效。
CREATE TABLE IF NOT EXISTS employee (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    username VARCHAR(32) NOT NULL UNIQUE,
    password_hash VARCHAR(160) NOT NULL,
    role VARCHAR(16) NOT NULL CHECK(role IN ('ADMIN','OPERATOR','SUPPORT','WAREHOUSE')),
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    token_version BIGINT NOT NULL DEFAULT 0
) ENGINE=InnoDB;
