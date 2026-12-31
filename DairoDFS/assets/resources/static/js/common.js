// 仿java
String.prototype.startsWith = function (str) {
    if (str == null || str == "" || this.length == 0
        || str.length > this.length)
        return false;
    if (this.substr(0, str.length) == str)
        return true;
    else
        return false;
    return true;
};

// 仿java
String.prototype.endsWith = function (str) {
    if (str == null || str == "" || this.length == 0
        || str.length > this.length)
        return false;
    if (this.substring(this.length - str.length) == str)
        return true;
    else
        return false;
    return true;
};

/**
 * 数据流量单位换算
 */
Number.prototype.toDataSize = function (fraction = 2) {
    if (this == null) {
        return "0B"
    }
    const value = this
    if (value >= 1024 * 1024 * 1024 * 1024) {
        return (this / (1024 * 1024 * 1024 * 1024)).toFixed(fraction) + "TB"
    }
    if (value >= 1024 * 1024 * 1024) {
        return (this / (1024 * 1024 * 1024)).toFixed(fraction) + "GB"
    }
    if (value >= 1024 * 1024) {
        return (this / (1024 * 1024)).toFixed(fraction) + "MB"
    }
    if (value >= 1024) {
        return (this / (1024)).toFixed(fraction) + "KB"
    }
    return this.toFixed(fraction) + "B"
}

/**
 * 日期格式化扩展
 * @param pattern
 * @returns {string}
 */
Date.prototype.dateFormat = function (pattern = "yyyy-MM-dd hh:mm:ss") {
    const o = {
        "M+": this.getMonth() + 1, // month
        "d+": this.getDate(), // day
        "h+": this.getHours(), // hour
        "m+": this.getMinutes(), // minute
        "s+": this.getSeconds(), // second
        "q+": Math.floor((this.getMonth() + 3) / 3), // quarter
        "S": this.getMilliseconds()
        // millisecond
    };

    if (/(y+)/.test(pattern)) {
        pattern = pattern.replace(RegExp.$1, (this.getFullYear() + "")
            .substr(4 - RegExp.$1.length));
    }

    for (var k in o) {
        if (new RegExp("(" + k + ")").test(pattern)) {
            pattern = pattern.replace(RegExp.$1, RegExp.$1.length == 1 ? o[k] :
                ("00" + o[k]).substr(("" + o[k]).length));
        }
    }
    return pattern;
}

$(function () {
    if ($(".app-sidebar").length > 0) {
        initTopBar();
    }
});

/**
 * 退出登录
 */
function logout() {
    $.ajaxByData("/api/login/logout").success(() => {
        localStorage.removeItem("name")
        localStorage.removeItem("isAdmin")
        localStorage.removeItem("isSub")
        window.location.href = "/login.html"
    }).delete()
}

/**
 * 获取url参数
 * @param key 参数名
 * @param def 参数不存在时的默认值
 * @returns {string}
 */
function getParam(key, def = "") {

    // 获取当前页面的 URL
    const urlParams = new URLSearchParams(window.location.search);

    // 获取单个参数值
    const value = urlParams.get(key);
    if (value == null) {
        return def
    }
    return value
}

/**
 * HTML转义,把文件名等用户输入的内容拼接到HTML里时使用
 * @param str 要转义的字符串
 * @returns {string}
 */
function escapeHtml(str) {
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;")
}

/**
 * 视频的扩展名(和服务器的一致),在视频播放页(video.html)里打开,可以选择清晰度
 */
const VIDEO_EXTS = ["mp4", "mov", "avi", "mkv", "flv", "rm", "rmvb", "3gp", "wmv", "webm", "mpg", "mpeg", "m2ts", "mts", "m4v", "asf", "vob", "f4v"]

/**
 * 是否视频文件
 * @param name 文件名
 */
function isVideoFile(name) {
    const ext = name.includes(".") ? name.split(".").pop().toLowerCase() : ""
    return VIDEO_EXTS.includes(ext)
}

/**
 * 复制文字到剪贴板
 * navigator.clipboard只在https或localhost下可以用,http下改用隐藏文本框+execCommand复制
 * @param text 要复制的文字
 * @param container 临时文本框放在哪里;在对话框里复制时要传对话框,否则对话框会把焦点抢回去,复制不到
 * @return 是否复制成功
 */
async function copyText(text, container = document.body) {
    if (navigator.clipboard && window.isSecureContext) {
        try {
            await navigator.clipboard.writeText(text)
            return true
        } catch (e) {
            //没有权限等情况,改用下面的方法
        }
    }
    const textarea = document.createElement("textarea")
    textarea.value = text
    textarea.readOnly = true
    textarea.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0"
    container.appendChild(textarea)
    textarea.select()
    let isOk = false
    try {
        isOk = document.execCommand("copy")
    } catch (e) {
        //浏览器不支持
    }
    textarea.remove()
    return isOk
}
