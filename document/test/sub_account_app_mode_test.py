#!/usr/bin/env python3
"""
子账户App功能模式(0:所有 1:文件模式 2:相册模式)的自动化测试

测试会在临时目录里新建数据目录和存储目录,启动DFS,不会影响任何已有的数据。

用法(在项目根目录执行):
    cargo build -p DairoDFS
    python3 document/test/sub_account_app_mode_test.py [新程序,默认target/debug/DairoDFS] [老程序(数据库版本7),不传时跳过升级测试]
"""

import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from recycle_test import Dfs  # noqa: E402

passed = 0
failed = []


def check(name, ok, detail=""):
    global passed
    if ok:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed.append(name)
        print(f"  ✗ {name} {detail}")


def edit(dfs, sub_id, name, **params):
    """添加或修改子账户,返回(状态码, 内容)"""
    data = {"id": sub_id, "name": name, "state": 1, "paths": ["/照片"], "perms": [3], **params}
    if sub_id == 0:
        data["pwd"] = "abc12345"
    return dfs.request("POST", "/api/sub_account/edit", data)


def get(dfs, path, **params):
    status, text = dfs.request("GET", path, params)
    assert status == 200, text
    return json.loads(text)


def login_modes(dfs, name):
    """以子账户登录,返回个人信息里的appModes"""
    token = dfs.token
    dfs.token = None
    try:
        status, text = dfs.request("POST", "/api/login/do_login", {"name": name, "pwd": "abc12345", "deviceId": "mode-test"})
        assert status == 200, text
        dfs.token = json.loads(text)["token"]
        return get(dfs, "/api/mine/info")["appModes"]
    finally:
        dfs.token = token


def test_modes(dfs):
    print("1. 设置和读取")
    dfs.request("POST", "/api/files/create_folder", {"folder": "/照片"})
    check("主账户总是所有", get(dfs, "/api/mine/info")["appModes"] == 0)
    check("新增子账户的详情默认所有", get(dfs, "/api/sub_account/detail", id=0)["appModes"] == 0)
    ids = {}
    for name, params, expect in [("default", {}, 0), ("file", {"appModes": 1}, 1), ("album", {"appModes": 2}, 2), ("all", {"appModes": 0}, 0)]:
        status, text = edit(dfs, 0, name, **params)
        assert status == 200, text
        ids[name] = int(json.loads(text))
        check(f"新增{name}:登录后是{expect}", login_modes(dfs, name) == expect)
        check(f"新增{name}:详情是{expect}", get(dfs, "/api/sub_account/detail", id=ids[name])["appModes"] == expect)
    modes = {it["name"]: it["appModes"] for it in get(dfs, "/api/sub_account/list")}
    check("列表返回模式", modes == {"default": 0, "file": 1, "album": 2, "all": 0}, modes)

    print("2. 修改")
    edit(dfs, ids["file"], "file", nickname="昵称")
    check("没有传时不修改", login_modes(dfs, "file") == 1)
    edit(dfs, ids["file"], "file", appModes=2)
    check("改为相册模式", login_modes(dfs, "file") == 2)
    edit(dfs, ids["file"], "file", appModes=0)
    check("改为所有", login_modes(dfs, "file") == 0)
    for value in [3, 4, -1]:
        status, text = edit(dfs, ids["album"], "album", appModes=value)
        check(f"不正确的值{value}被拒绝", status != 200 and "App功能模式不正确" in text, f"{status} {text}")
    check("被拒绝后保持原来的设置", login_modes(dfs, "album") == 2)


def test_upgrade(old_exe, new_exe):
    print("3. 从数据库版本7升级")
    root = tempfile.mkdtemp(prefix="dfs-app-mode-upgrade-")
    dfs = Dfs(old_exe, root)
    try:
        dfs.start()
        dfs.install()
        con = dfs.db()
        check("老版本的数据库版本是7", con.execute("pragma user_version").fetchone()[0] == 7)
        dfs.request("POST", "/api/files/create_folder", {"folder": "/照片"})
        status, text = edit(dfs, 0, "kid")
        assert status == 200, text
        dfs.stop()

        # debug程序运行时从磁盘读取建表语句,老程序也会建出appModes列,先删除,确保测到升级时加列
        columns = [it[0] for it in con.execute("select name from pragma_table_info('user')")]
        if "appModes" in columns:
            con.execute("alter table user drop column appModes")
            con.commit()
        con.close()

        dfs.exe = new_exe
        dfs.start()
        dfs.login()
        con = dfs.db()
        check("数据库版本是8", con.execute("pragma user_version").fetchone()[0] == 8)
        con.close()
        check("已有的子账户是所有", login_modes(dfs, "kid") == 0)
        edit(dfs, int(json.loads(text)), "kid", appModes=1)
        check("升级后可以修改", login_modes(dfs, "kid") == 1)
    finally:
        dfs.stop()
        shutil.rmtree(root, ignore_errors=True)


def main():
    exe = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else "target/debug/DairoDFS")
    root = tempfile.mkdtemp(prefix="dfs-app-mode-")
    dfs = Dfs(exe, root)
    try:
        dfs.start()
        dfs.install()
        test_modes(dfs)
    finally:
        dfs.stop()
        shutil.rmtree(root, ignore_errors=True)
    if len(sys.argv) > 2:
        test_upgrade(os.path.abspath(sys.argv[2]), exe)
    else:
        print("3. 没有传老程序,跳过升级测试")
    print(f"\n通过:{passed} 失败:{len(failed)}")
    for it in failed:
        print(f"  ✗ {it}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
