#!/usr/bin/env python3
"""
CR3和JPG(相机RAW+JPEG模式)关联的自动化测试

测试会在临时目录里新建数据目录和存储目录,启动DFS,不会影响任何已有的数据。
需要本机安装exiftool和Pillow。默认用内嵌缩略图的小文件代替CR3,传入真实的CR3时再用真实文件测一遍。
服务器的时区设置为UTC,确认和相机的时区不一样时也能正确判断。

用法(在项目根目录执行):
    cargo build -p DairoDFS
    python3 document/test/raw_jpg_test.py [真实的CR3文件] [和CR3一起拍摄的JPG]
"""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from recycle_test import Dfs  # noqa: E402

EXE = os.path.abspath("target/debug/DairoDFS")
TIME = "2024:07:14 16:38:52"
RED, BLUE, GREEN = (200, 30, 30), (30, 30, 200), (30, 160, 30)
passed = 0
failed = []
count = 0


def check(name, ok, detail=""):
    global passed
    if ok:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed.append(name)
        print(f"  ✗ {name} {detail}")


def exif(path, *args):
    subprocess.run(["exiftool", "-q", "-overwrite_original", *args, path], check=True)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def jpg(folder, color, date=TIME, size=(640, 480)):
    """每次生成的内容都不同"""
    global count
    count += 1
    path = os.path.join(folder, f"{count}.jpg")
    Image.new("RGB", size, color).save(path, "JPEG")
    exif(path, f"-UserComment=t{count}", *([f"-ExifIFD:DateTimeOriginal={date}", f"-ExifIFD:CreateDate={date}"] if date else []))
    return read(path)


def cr3(folder, date=TIME):
    """内嵌红色缩略图的小文件,代替CR3"""
    global count
    count += 1
    small = os.path.join(folder, f"small{count}.jpg")
    Image.new("RGB", (160, 120), RED).save(small, "JPEG")
    path = os.path.join(folder, f"{count}.jpg")
    with open(path, "wb") as f:
        f.write(jpg(folder, GREEN, date))
    exif(path, f"-ThumbnailImage<={small}")
    return read(path)


class Env:
    def __init__(self, dfs):
        self.dfs = dfs

    def ok(self, method, path, params=None):
        status, text = self.dfs.request(method, path, params)
        assert status == 200, f"{method} {path} {params} {status} {text}"
        return json.loads(text) if text else None

    def names(self, folder):
        return sorted(it["name"] for it in self.ok("GET", "/api/files/list", {"folder": folder})["list"])

    def upload(self, path, data, wait=True):
        """上传并返回文件ID(JPG可能马上就成为CR3的预览图,没有自己的记录,这时返回None)"""
        try:
            self.dfs.upload(path, data)
        except StopIteration:
            pass
        fid = self.id(path)
        if wait:
            self.wait()
        return fid

    def id(self, path):
        folder, name = path.strip("/").split("/")
        row = self.dfs.db().execute(
            "select f.id from dfs_file f join dfs_file p on p.id = f.parentId where p.name = ? and f.name = ? and f.isHistory = 0 "
            "and f.deleteDate is null", (folder, name)).fetchone()
        return row[0] if row else None

    def wait(self):
        for _ in range(1200):  # 调试版解码真实的照片比较慢
            if self.dfs.db().execute("select count(*) from dfs_file where storageId > 0 and isExtra = 0 and state = 0").fetchone()[0] == 0:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("文件处理超时")
        errors = self.dfs.db().execute("select name, stateMsg from dfs_file where state = 2").fetchall()
        assert not errors, errors

    def get(self, path):
        req = urllib.request.Request(self.dfs.url + path, headers={"Authorization": "Bearer " + self.dfs.token})
        with urllib.request.urlopen(req) as res:
            return res.read()

    def fetch(self, path, etag=None):
        """返回(状态码, ETag, 缓存方式)"""
        headers = {"Authorization": "Bearer " + self.dfs.token, **({"If-None-Match": etag} if etag else {})}
        try:
            with urllib.request.urlopen(urllib.request.Request(self.dfs.url + path, headers=headers)) as res:
                return res.status, res.headers["etag"], res.headers["cache-control"]
        except urllib.error.HTTPError as err:
            return err.code, err.headers["etag"], err.headers["cache-control"]

    def extra(self, fid, name):
        return self.get(f"/api/files/extra/{fid}/{name}")

    def color(self, fid, name):
        r, g, b = Image.open(io.BytesIO(self.extra(fid, name))).convert("RGB").getpixel((5, 5))
        return "red" if r > 150 else "blue" if b > 150 else "green" if g > 120 else (r, g, b)

    def exists(self, data):
        return self.ok("GET", "/api/file_upload/exists", {"md5": hashlib.md5(data).hexdigest()})

    def trash(self):
        return {it["name"]: it["id"] for it in self.ok("GET", "/api/trash/list")}


def rows(e, fid):
    """附属文件:{名称: (扩展名, 存储文件ID)}"""
    return {it[0]: (it[1], it[2]) for it in e.dfs.db().execute("select name, ext, storageId from dfs_file where parentId = ? and isExtra = 1", (fid,))}


def count_rows(e, folder):
    """文件夹下的所有记录(包括附属文件、历史版本)"""
    return e.dfs.db().execute(
        "with recursive t(id) as (select id from dfs_file where name = ? and storageId = 0 union select f.id from dfs_file f join t on f.parentId = t.id) "
        "select count(*) - 1 from t", (folder,)).fetchone()[0]


def orphans(e):
    """所属文件已经不存在的附属文件"""
    return e.dfs.db().execute("select count(*) from dfs_file where isExtra = 1 and parentId not in (select id from dfs_file)").fetchone()[0]


def reset_sqls():
    """高级页面上的重置语句,直接从网页里取,保证测试的和实际执行的一样"""
    with open("DairoDFS/assets/resources/advanced.html", encoding="utf-8") as f:
        return [sql for sql in re.findall(r'val\("(delete from dfs_file .*?)"\)', f.read())]


def run(e, tmp):
    print("1. 先上传CR3,后上传JPG")
    raw = e.upload("/a/IMG_1.CR3", cr3(tmp))
    check("没有JPG时从CR3里提取", e.color(raw, "preview") == "red" and e.color(raw, "thumb") == "red")
    old = rows(e, raw)
    data = jpg(tmp, BLUE)
    photo = e.upload("/a/img_1.jpg", data)
    check("列表只显示CR3(文件名不区分大小写)", e.names("/a") == ["IMG_1.CR3"], e.names("/a"))
    check("只有CR3、preview、thumb三条记录", count_rows(e, "a") == 3 and e.id("/a/img_1.jpg") is None, count_rows(e, "a"))
    check("预览图就是上传的JPG", e.extra(raw, "preview") == data and rows(e, raw)["preview"][0] == "jpg")
    check("缩略图换成JPG的", e.color(raw, "thumb") == "blue")
    db = e.dfs.db()
    check("之前提取的预览图和缩略图已经删除", all(
        db.execute("select count(*) from dfs_file where storageId = ?", (it[1],)).fetchone()[0] == 0
        and db.execute("select count(*) from dfs_file_delete where storageId = ?", (it[1],)).fetchone()[0] == 1 for it in old.values()))
    ids = [it[0] for it in e.ok("GET", "/api/files/album")]
    check("相册只显示CR3", raw in ids and photo not in ids)
    check("JPG仍然算已经上传(不会重复备份)", e.exists(data))
    e.upload("/a/IMG_1.JPG", data)
    check("再次上传同一张JPG:仍然只有三条记录", e.names("/a") == ["IMG_1.CR3"] and count_rows(e, "a") == 3, count_rows(e, "a"))

    print("2. 先上传JPG,后上传CR3;一起上传")
    data2 = jpg(tmp, BLUE)
    e.upload("/b/IMG_2.JPEG", data2)
    check("单独的JPG正常显示", e.names("/b") == ["IMG_2.JPEG"])
    raw2 = e.upload("/b/IMG_2.cr3", cr3(tmp))
    check("只显示CR3,只有三条记录", e.names("/b") == ["IMG_2.cr3"] and count_rows(e, "b") == 3, (e.names("/b"), count_rows(e, "b")))
    check("直接使用JPG", e.extra(raw2, "preview") == data2 and e.color(raw2, "thumb") == "blue")
    for folder, exts in (("c", ("CR3", "JPG")), ("c2", ("JPG", "CR3"))):
        for i in range(5):
            for ext in exts:
                e.upload(f"/{folder}/{i}.{ext}", cr3(tmp) if ext == "CR3" else jpg(tmp, BLUE), wait=False)
        e.wait()
        check(f"连续上传5组({'、'.join(exts)}的顺序)", e.names("/" + folder) == [f"{i}.CR3" for i in range(5)] and count_rows(e, folder) == 15
              and all(e.color(e.id(f"/{folder}/{i}.CR3"), n) == "blue" for i in range(5) for n in ("preview", "thumb")), (e.names("/" + folder), count_rows(e, folder)))
    check("没有多余的附属文件", orphans(e) == 0, orphans(e))

    print("3. 不对应的JPG")
    for name, date in [("拍摄时间不同", "2024:07:14 16:38:53"), ("没有拍摄时间", None)]:
        raw3 = e.upload(f"/d/{name}.CR3", cr3(tmp))
        e.upload(f"/d/{name}.JPG", jpg(tmp, BLUE, date))
        check(f"{name}:两张都显示,从CR3提取", {f"{name}.CR3", f"{name}.JPG"} <= set(e.names("/d")) and e.color(raw3, "preview") == "red")
    raw3 = e.upload("/d1/A.CR3", cr3(tmp))
    e.upload("/d2/A.JPG", jpg(tmp, BLUE))
    e.upload("/d1/B.JPG", jpg(tmp, BLUE))
    check("文件夹不同、文件名不同:都显示", e.names("/d1") == ["A.CR3", "B.JPG"] and e.names("/d2") == ["A.JPG"] and e.color(raw3, "preview") == "red")
    edited = jpg(tmp, GREEN, size=(320, 240))
    urls = [f"/api/files/extra/{raw}/preview", f"/api/files/thumb/{raw}", f"/api/files/thumb_online/{raw}?width=80&height=80"]
    tags = [e.fetch(it) for it in urls]
    check("浏览器每次都确认CR3的图片有没有变化,没有变化时返回304", all(it[2] == "private, no-cache" for it in tags)
          and all(e.fetch(url, it[1])[0] == 304 for url, it in zip(urls, tags)), tags)
    e.upload("/a/IMG_1.JPG", edited)
    check("修图后重新上传JPG(拍摄时间不变):预览图和缩略图换成新的,仍然只有三条记录", e.names("/a") == ["IMG_1.CR3"] and count_rows(e, "a") == 3
          and e.extra(raw, "preview") == edited and e.color(raw, "thumb") == "green", (e.names("/a"), count_rows(e, "a")))
    check("替换之后浏览器能得到新的图片", all(e.fetch(url, it[1])[0] == 200 for url, it in zip(urls, tags)))
    check("原来的JPG不再算已经上传", e.exists(edited) and not e.exists(data))
    e.upload("/a/IMG_1.JPG", jpg(tmp, BLUE, "2024:07:14 16:38:53"))
    check("拍摄时间不同的JPG不替换", e.names("/a") == ["IMG_1.CR3", "IMG_1.JPG"] and e.extra(raw, "preview") == edited)
    e.upload("/h/A.JPG", jpg(tmp, GREEN))
    e.upload("/h/A.JPG", jpg(tmp, BLUE))
    e.upload("/h/A.CR3", cr3(tmp))
    check("JPG有历史版本时不关联,历史版本不丢", e.names("/h") == ["A.CR3", "A.JPG"]
          and e.dfs.db().execute("select count(*) from dfs_file where name = 'A.JPG' and isHistory = 1").fetchone()[0] == 1, e.names("/h"))

    print("4. 重命名、移动、复制")
    e.ok("PUT", "/api/files/rename", {"id": raw2, "name": "新.CR3"})
    e.ok("POST", "/api/files/move", {"ids": raw2, "targetFolder": "/m", "isOverWrite": "false"})
    check("重命名、移动之后预览图不变", e.names("/b") == [] and e.names("/m") == ["新.CR3"] and e.extra(raw2, "preview") == data2)
    e.ok("POST", "/api/files/copy", {"ids": raw2, "targetFolder": "/m", "isOverWrite": "false"})
    e.ok("POST", "/api/files/copy", {"ids": raw2, "targetFolder": "/n", "isOverWrite": "false"})
    e.wait()
    copies = [e.id("/m/新(1).CR3"), e.id("/n/新.CR3")]
    check("复制时JPG一起复制", all(e.extra(it, "preview") == data2 and rows(e, it)["preview"][0] == "jpeg" and e.color(it, "thumb") == "blue" for it in copies))
    same = cr3(tmp)
    e.upload("/q1/S.CR3", same)
    e.upload("/q2/S.CR3", same)
    linked = jpg(tmp, BLUE)
    e.upload("/q2/S.JPG", linked)
    e.ok("POST", "/api/files/copy", {"ids": e.id("/q2/S.CR3"), "targetFolder": "/q1", "isOverWrite": "true"})
    e.wait()
    check("复制到有同一个CR3(没有JPG)的文件夹:JPG也带过去", e.extra(e.id("/q1/S.CR3"), "preview") == linked and count_rows(e, "q1") == 3)

    print("5. 删除、还原、彻底删除")
    e.ok("DELETE", "/api/files/delete", {"ids": raw2})
    check("垃圾箱只显示CR3", list(e.trash()) == ["新.CR3"], e.trash())
    e.ok("PUT", "/api/trash/recover", {"ids": raw2})
    check("还原之后预览图还在", "新.CR3" in e.names("/m") and e.extra(raw2, "preview") == data2 and not e.trash())
    e.ok("DELETE", "/api/files/delete", {"ids": raw2})
    e.ok("DELETE", "/api/trash/delete", {"ids": raw2})
    check("彻底删除时附属文件一起删除", not e.trash() and not rows(e, raw2))
    check("复制出来的不受影响,仍然算已经上传", all(e.extra(it, "preview") == data2 for it in copies) and e.exists(data2))
    e.ok("DELETE", "/api/files/delete", {"ids": copies})
    check("全部在垃圾箱里时,不算已经上传", not e.exists(data2))
    e.ok("PUT", "/api/trash/recover", {"ids": copies})
    e.upload("/n/新.CR3", cr3(tmp))
    check("上传内容不同的CR3覆盖时,原来的JPG跟着历史版本保留", e.extra(copies[1], "preview") == data2 and e.color(e.id("/n/新.CR3"), "preview") == "red")

    print("6. 重置附属文件、分享、关闭缩略图")
    sqls = reset_sqls()
    check("网页上有4个重置语句", len(sqls) == 4, sqls)
    keep = e.id("/c/0.CR3")
    content = e.extra(keep, "preview")
    for sql in sqls:
        e.ok("POST", "/api/advanced/exec_sql", {"sql": sql})
        e.ok("POST", "/api/advanced/re_handle", {})
        e.wait()
        check(f"执行后JPG不丢: {sql.split(';')[0][32:]}", e.names("/c") == [f"{i}.CR3" for i in range(5)] and count_rows(e, "c") == 15
              and e.extra(keep, "preview") == content and e.color(keep, "thumb") == "blue" and e.color(raw3, "preview") == "red", count_rows(e, "c"))

    folder_id = next(it["id"] for it in e.ok("GET", "/api/files/list", {"folder": ""})["list"] if it["name"] == "m")
    share = e.ok("POST", "/api/files/share", {"ids": folder_id, "endDateTime": 0, "pwd": ""})
    eid = e.ok("GET", "/api/my_share/detail", {"id": share})["url"].split("/share/")[1].split("/")[0]
    names = sorted(it["name"] for it in e.ok("GET", f"/api/share/{eid}/list", {"folder": "/m"}))
    check("分享里只显示CR3", names == ["新(1).CR3"], names)
    e.ok("POST", f"/api/share/{eid}/save_to", {"folder": "/m", "names": names[0], "target": "/s"})
    e.wait()
    check("转存时JPG一起转存", e.names("/s") == names and e.extra(e.id("/s/" + names[0]), "preview") == data2, e.names("/s"))
    e.dfs.db().execute("update user set handleThumb = 0")
    raw4 = e.upload("/z/Z.CR3", cr3(tmp))
    e.upload("/z/Z.JPG", jpg(tmp, BLUE))
    check("设置了不生成缩略图时也关联", e.names("/z") == ["Z.CR3"] and e.color(raw4, "preview") == "blue" and count_rows(e, "z") == 2, e.names("/z"))
    e.dfs.db().execute("update user set handleThumb = 1")

    print("7. 存储文件回收之后JPG还在")
    path = e.dfs.db().execute("select path from storage_file where id = ?", (rows(e, keep)["preview"][1],)).fetchone()[0]
    for api in ("clear_file_delete", "recycle_now"):
        e.ok("POST", "/api/advanced/" + api)
        for _ in range(100):
            time.sleep(0.1)
            if "运行中" not in e.ok("GET", "/api/advanced/info")["recycleStorageTimerState"]:
                break
    left = e.dfs.db().execute("select count(*) from dfs_file_delete").fetchone()[0]
    check("JPG原来的记录清理之后,存储文件还在", left == 0 and read(path) == content and e.extra(keep, "preview") == content, left)
    check("没有多余的附属文件", orphans(e) == 0, orphans(e))


def run_real(e, tmp, path, jpg_path=None):
    print("8. 真实的CR3" + ("和JPG" if jpg_path else ""))
    if jpg_path:
        data = read(jpg_path)
    else:
        date = subprocess.run(["exiftool", "-s3", "-ExifIFD:DateTimeOriginal", path], capture_output=True, check=True, text=True).stdout.strip()
        data = jpg(tmp, BLUE, date)
    raw = e.upload("/r/IMG.CR3", read(path))
    first = e.extra(raw, "preview")
    e.upload("/r/IMG.JPG", data)
    check("服务器时区和相机不同时也能关联", e.names("/r") == ["IMG.CR3"] and count_rows(e, "r") == 3 and e.extra(raw, "preview") == data and first != data, e.names("/r"))
    for it in e.dfs.db().execute("select name, ext, size, contentType, storageId, isExtra from dfs_file where id = ? or parentId = ?", (raw, raw)):
        print("  ", it)


def main():
    os.environ["TZ"] = "UTC"
    root = tempfile.mkdtemp(prefix="dfs-raw-jpg-test-")
    dfs = Dfs(EXE, root)
    try:
        dfs.start()
        dfs.install()
        e = Env(dfs)
        run(e, root)
        if len(sys.argv) > 1:
            run_real(e, root, *sys.argv[1:3])
    finally:
        dfs.stop()
        shutil.rmtree(root, ignore_errors=True)
    print(f"\n通过{passed}项,失败{len(failed)}项")
    for it in failed:
        print("  失败:", it)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
