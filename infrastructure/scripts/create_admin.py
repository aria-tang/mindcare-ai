"""创建后台管理员账号（Step 5 引导脚本）。

用法：
  uv run python infrastructure/scripts/create_admin.py <username> <password> <role>

role 取值：super_admin / ops / content_reviewer / safety_reviewer / auditor / readonly
密码需满足后台策略（≥10 位、至少 3 类字符、非常见弱密码）。
"""

from __future__ import annotations

import sys

from sqlalchemy import select

from mindcare.infrastructure.db.session import SessionLocal
from mindcare.modules.identity.domain.enums import AdminRole, AdminStatus
from mindcare.modules.identity.domain.password import (
    check_admin_password_strength,
    hash_password,
)
from mindcare.modules.identity.infrastructure.models import AdminUser


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__)
        return 2
    username, password, role_raw = argv[1], argv[2], argv[3]
    try:
        role = AdminRole(role_raw)
    except ValueError:
        print(f"角色非法：{role_raw}")
        return 2

    problems = check_admin_password_strength(password)
    if problems:
        print("密码不符合策略：" + "；".join(problems))
        return 2

    with SessionLocal() as session:
        if session.scalar(select(AdminUser).where(AdminUser.username == username)):
            print(f"账号已存在：{username}")
            return 1
        session.add(
            AdminUser(
                username=username,
                display_name=username,
                password_hash=hash_password(password),
                role=role,
                status=AdminStatus.ACTIVE,
                must_change_password=True,
            )
        )
        session.commit()
    print(f"已创建管理员 {username}（角色 {role.value}），首次登录需修改密码")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
