# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""云端控制面与 Worker（可选模块，依赖组 ``cloud``）。

本包只应在云端服务器或联调环境导入；本地 keeper 不依赖这里的任何模块。
导入子模块前需安装 ``pip install -e ".[cloud]"``。
"""
