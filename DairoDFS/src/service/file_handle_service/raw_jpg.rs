//! 相机RAW+JPEG模式拍摄的照片:CR3的预览图直接使用一起拍摄的JPG,不从CR3里提取
//!
//! 对应的条件:同一个文件夹,文件名相同(不区分大小写),EXIF里的拍摄时间相同,分辨率可以不同
//! CR3和JPG不管先上传哪个都会处理:处理CR3时查找JPG,处理JPG时查找CR3
//! JPG成为CR3的附属文件(preview)之后,删除JPG自己的记录,以后跟随CR3一起移动、删除、还原
//!
//! 这个附属文件是上传的原件,不能重新生成。用扩展名区分:上传的是jpg或jpeg,程序生成的附属文件扩展名为空
//! 重置附属文件(advanced.html)、复制文件、双向同步冲突时都不能丢掉它

use super::extra;
use super::image::{PREVIEW_NAME, THUMB_NAME};
use super::options::HandleOptions;
use crate::dao::dfs_file_dao;
use crate::dao::dfs_file_dao::DfsFile;
use crate::service::{dfs_file_delete_service, storage_service};
use crate::util::media::{self, image_util, raw_util};
use crate::web::biz_error::BizError;
use crate::{biz_errorf, db, system_config};
use sqlx_context::DbContext;
use std::path::Path;

/// 可以关联JPG的RAW图片
const RAW_EXT: &str = "cr3";

/// 相机生成的JPG的扩展名
const JPG_EXTS: [&str; 2] = ["jpg", "jpeg"];

/// 是否是可以关联JPG的RAW图片
pub fn is_raw(ext: &str) -> bool {
    ext == RAW_EXT
}

/// 附属文件是否是上传的JPG(原件)
/// - name 附属文件名
/// - ext 附属文件的扩展名
pub fn is_raw_jpg(name: &str, ext: &str) -> bool {
    name == PREVIEW_NAME && JPG_EXTS.contains(&ext)
}

/// 处理CR3时,查找已经上传的JPG
pub async fn link_raw(file: &DfsFile, path: &Path, options: &HandleOptions) -> Result<(), String> {
    if !is_raw(&file.ext) {
        return Ok(());
    }
    for ext in JPG_EXTS {
        let Some(jpg) = select_sibling(file, ext).await? else {
            continue;
        };
        let Ok(jpg_path) = extra::storage_path(&jpg).await else {
            //JPG的存储文件不存在,仍然从CR3里提取
            continue;
        };
        if link(file, path, &jpg, &jpg_path, options).await? {
            return Ok(());
        }
    }
    Ok(())
}

/// 处理JPG时,查找已经上传的CR3
/// - return 是否已经成为CR3的预览图(JPG自己的记录已经删除)
pub async fn link_jpg(file: &DfsFile, path: &Path, options: &HandleOptions) -> Result<bool, String> {
    if !JPG_EXTS.contains(&file.ext.as_str()) {
        return Ok(false);
    }
    let Some(raw) = select_sibling(file, RAW_EXT).await? else {
        return Ok(false);
    };
    let Ok(raw_path) = extra::storage_path(&raw).await else {
        return Ok(false);
    };
    link(&raw, &raw_path, file, path, options).await
}

/// 读取作为预览图的JPG,重新生成CR3的缩略图时使用,没有时返回None
pub async fn read(file: &DfsFile) -> Result<Option<Vec<u8>>, String> {
    if !is_raw(&file.ext) {
        return Ok(None);
    }
    let Some(jpg) = extra::get(file, PREVIEW_NAME).await?.filter(|it| is_raw_jpg(&it.name, &it.ext)) else {
        return Ok(None);
    };
    let path = extra::storage_path(&jpg).await?;
    Ok(Some(tokio::fs::read(path).await.map_err(|e| e.to_string())?))
}

/// 复制CR3时,作为预览图的JPG一起复制(缩略图由处理任务生成)
pub async fn copy(ctx: &mut DbContext, source_id: i64, target_id: i64) -> Result<(), BizError> {
    let Some(jpg) = dfs_file_dao::select_extra(&mut *ctx, source_id, PREVIEW_NAME).await?.filter(|it| is_raw_jpg(&it.name, &it.ext)) else {
        return Ok(());
    };
    if let Some(old) = dfs_file_dao::select_extra(&mut *ctx, target_id, PREVIEW_NAME).await? {
        //目标位置已经有同一个CR3
        if is_raw_jpg(&old.name, &old.ext) {
            return Ok(());
        }
    }
    let target = dfs_file_dao::select_one(&mut *ctx, target_id).await?;
    replace(ctx, &target, PREVIEW_NAME, &jpg.ext, jpg.storageId, jpg.size).await.map_err(|e| biz_errorf!("{}", e))
}

/// 同一个文件夹下,文件名相同、扩展名不同的文件(历史版本和已经删除的文件不关联)
async fn select_sibling(file: &DfsFile, ext: &str) -> Result<Option<DfsFile>, String> {
    let Some((stem, _)) = file.name.rsplit_once('.') else {
        return Ok(None);
    };
    if file.isHistory == 1 || file.deleteDate.is_some() {
        return Ok(None);
    }
    let name = format!("{}.{}", stem, ext);
    let sibling = dfs_file_dao::select_by_parent_id_and_name(&mut lib_db::get_context(), file.userId, file.parentId, &name)
        .await
        .map_err(|e| e.to_string())?;
    Ok(sibling.filter(|it| it.storageId > 0))
}

/// 拍摄时间相同时,将JPG作为CR3的预览图,删除之前从CR3里提取的预览图和缩略图,以及JPG自己的记录
/// - return 是否成功,不对应时返回false
async fn link(raw: &DfsFile, raw_path: &Path, jpg: &DfsFile, jpg_path: &Path, options: &HandleOptions) -> Result<bool, String> {
    if !can_link(&mut lib_db::get_context(), raw, jpg).await? {
        return Ok(false);
    }
    let raw_time = raw_util::capture_time(raw_path).await?;
    if raw_time.is_empty() || raw_time != raw_util::capture_time(jpg_path).await? {
        return Ok(false);
    }

    //JPG不能解码时不使用,避免CR3没有可以显示的图片
    let data = tokio::fs::read(jpg_path).await.map_err(|e| e.to_string())?;
    let max_size = system_config::get().thumb_max_size.max(1) as u32;
    let need_thumb = options.thumb;
    let thumb = media::blocking(move || {
        if need_thumb {
            return image_util::resize(&data, max_size, 85).map(Some);
        }
        image_util::decode(&data).map(|_| None)
    })
    .await;
    let thumb = match thumb {
        Ok(Some(data)) => {
            let storage = storage_service::save_data(&data).await.map_err(|e| e.to_string())?;
            Some((storage.id, data.len() as i64))
        }
        Ok(None) => None,
        Err(e) => {
            eprintln!("-->文件:{}不能作为CR3的预览图: {}", jpg.id, e);
            return Ok(false);
        }
    };

    let mut ctx = db::begin().await.map_err(|e| e.to_string())?;
    for old in [raw, jpg] {
        //处理的过程中文件可能已经被移动、删除或者覆盖
        let is_same = dfs_file_dao::select_one(&mut ctx, old.id)
            .await
            .is_ok_and(|it| it.parentId == old.parentId && it.name == old.name && it.isHistory == 0 && it.deleteDate.is_none());
        if !is_same {
            return Ok(false);
        }
    }
    if !can_link(&mut ctx, raw, jpg).await? {
        return Ok(false);
    }
    replace(&mut ctx, raw, PREVIEW_NAME, &jpg.ext, jpg.storageId, jpg.size).await?;
    match thumb {
        Some((storage_id, size)) => replace(&mut ctx, raw, THUMB_NAME, "", storage_id, size).await?,
        //设置了不生成缩略图:之前从CR3里提取的和预览图不一致,也要删除
        None => remove(&mut ctx, raw, THUMB_NAME).await?,
    }
    dfs_file_delete_service::delete_one(&mut ctx, jpg).await.map_err(|e| e.to_string())?;
    db::commit(ctx).await.map_err(|e| e.to_string())?;
    Ok(true)
}

/// 关联之后会不会丢失上传的文件:
/// - CR3已经有另一张上传的JPG(比如修图之后导出的同名JPG),替换会丢掉原来的
/// - JPG有历史版本,删除JPG的记录之后历史版本就看不到了
///
/// 这两种情况不关联,JPG正常显示在列表里
async fn can_link(ctx: &mut DbContext, raw: &DfsFile, jpg: &DfsFile) -> Result<bool, String> {
    let preview = dfs_file_dao::select_extra(&mut *ctx, raw.id, PREVIEW_NAME).await.map_err(|e| e.to_string())?;
    if preview.is_some_and(|it| is_raw_jpg(&it.name, &it.ext) && it.storageId != jpg.storageId) {
        return Ok(false);
    }
    let history = dfs_file_dao::select_history(&mut *ctx, jpg.userId, jpg.parentId, &jpg.name).await.map_err(|e| e.to_string())?;
    Ok(history.is_empty())
}

/// 替换附属文件
async fn replace(ctx: &mut DbContext, file: &DfsFile, name: &str, ext: &str, storage_id: i64, size: i64) -> Result<(), String> {
    remove(ctx, file, name).await?;
    extra::insert(ctx, file, name, ext, storage_id, size, "image/jpeg").await
}

/// 附属文件移到彻底删除表,不再使用的存储文件由定时任务回收
async fn remove(ctx: &mut DbContext, file: &DfsFile, name: &str) -> Result<(), String> {
    if let Some(old) = dfs_file_dao::select_extra(&mut *ctx, file.id, name).await.map_err(|e| e.to_string())? {
        dfs_file_delete_service::delete_extra(ctx, old.id).await.map_err(|e| e.to_string())?;
    }
    Ok(())
}
