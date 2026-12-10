package ati.app

import android.content.ContentResolver
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.ImageDecoder
import android.graphics.pdf.PdfRenderer
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import android.util.Base64
import ati.core.agent.formatDuration
import ati.core.llm.LlmImage
import ati.core.look.DocumentError
import ati.core.look.SHOW_MAX_BYTES
import ati.core.look.Shown
import ati.core.look.ShownKind
import ati.core.look.decodeText
import ati.core.look.documentText
import ati.core.look.humanSize
import ati.core.look.kindOf
import ati.core.look.whyNotShown
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream

/*
 * 「给她看」（B1）：把用户选的那一个文件读成 [Shown]——图片缩小编码、文字取出来、PDF 前几页画成图、视频抽几帧。
 *
 * 只读用户在系统的选择器里选的、或者从别的应用「分享」过来的那一个（content:// 开头的地址，系统给了这一次的读取许可）。
 * 不认 file:// 这种直接指向文件路径的地址（别的应用可以借它指向她自己的私有目录）。
 * 读出来的东西只在内存里，交给看图或摘录以后就丢，不存盘，不进日志。在后台线程里调用。
 */

/** 读不了。message 可以直接给用户看。 */
internal class ShowError(message: String) : Exception(message)

/** 用户选好、还没交给她的那一样。 */
internal class Picked(val uri: Uri, val name: String, val sizeBytes: Long, val mime: String?, val kind: ShownKind) {
    fun describe(): String = "${kind.label}「$name」（${humanSize(sizeBytes)}）"
}

internal class ShowReader(private val context: Context) {
    private val resolver: ContentResolver get() = context.contentResolver

    /** 看一眼选的是什么：名字、大小、种类。认不了、太大、地址不对时抛 [ShowError]。 */
    fun pick(uri: Uri, mimeHint: String?): Picked {
        if (uri.scheme != ContentResolver.SCHEME_CONTENT) throw ShowError("这个文件的来路不对（只收从系统的选择器或者「分享」给过来的文件）。")
        if (uri.authority?.startsWith(context.packageName) == true) throw ShowError("这是她自己的文件，不用给她看。")
        var name: String? = null
        var size = -1L
        try {
            resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { cursor ->
                if (cursor.moveToFirst()) {
                    val nameAt = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    val sizeAt = cursor.getColumnIndex(OpenableColumns.SIZE)
                    if (nameAt >= 0 && !cursor.isNull(nameAt)) name = cursor.getString(nameAt)
                    if (sizeAt >= 0 && !cursor.isNull(sizeAt)) size = cursor.getLong(sizeAt)
                }
            }
        } catch (error: SecurityException) {
            throw ShowError("没有拿到读这个文件的许可，请重新选一次。")
        } catch (error: RuntimeException) {
            throw ShowError("读不了这个文件的信息。")
        }
        val mime = mimeHint?.takeIf { it.isNotBlank() && it != "*/*" } ?: resolver.getType(uri)
        val shownName = name?.takeIf { it.isNotBlank() } ?: "没有名字的文件"
        val kind = kindOf(shownName, mime) ?: throw ShowError(whyNotShown(shownName, mime))
        if (size > SHOW_MAX_BYTES) throw ShowError("文件太大了（${humanSize(size)}），最多 ${humanSize(SHOW_MAX_BYTES)}。")
        return Picked(uri, shownName, maxOf(size, 0L), mime, kind)
    }

    /** 读成交给看图或摘录的样子。 */
    fun read(picked: Picked): Shown = try {
        when (picked.kind) {
            ShownKind.IMAGE -> image(picked)
            ShownKind.TEXT -> text(picked)
            ShownKind.DOCUMENT -> document(picked)
            ShownKind.PDF -> pdf(picked)
            ShownKind.VIDEO -> video(picked)
        }
    } catch (error: ShowError) {
        throw error
    } catch (error: SecurityException) {
        throw ShowError("没有拿到读这个文件的许可，请重新选一次。")
    } catch (error: IOException) {
        throw ShowError("读这个文件时出错了。")
    } catch (error: OutOfMemoryError) {
        throw ShowError("这个文件太大，手机一下子读不下。")
    } catch (error: RuntimeException) {
        throw ShowError("读这个文件时出错了。")
    }

    // ---- 图片 ----

    private fun image(picked: Picked): Shown {
        var width = 0
        var height = 0
        val bitmap = try {
            if (Build.VERSION.SDK_INT >= 28) {
                // 安卓 9 起：系统的新解码器认 HEIC，也会照照片里记的方向把它转正
                ImageDecoder.decodeBitmap(ImageDecoder.createSource(resolver, picked.uri)) { decoder, info, _ ->
                    width = info.size.width
                    height = info.size.height
                    val longest = maxOf(width, height)
                    if (longest > IMAGE_EDGE) {
                        val scale = IMAGE_EDGE.toFloat() / longest
                        decoder.setTargetSize(maxOf(1, (width * scale).toInt()), maxOf(1, (height * scale).toInt()))
                    }
                    decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                }
            } else {
                // 安卓 8：老办法，先量大小再按倍数缩着读（不转方向）
                val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                open(picked).use { BitmapFactory.decodeStream(it, null, bounds) }
                width = bounds.outWidth
                height = bounds.outHeight
                if (width <= 0 || height <= 0) throw ShowError(IMAGE_BROKEN)
                var sample = 1
                while (maxOf(width, height) / (sample * 2) >= IMAGE_EDGE) sample *= 2
                open(picked).use { BitmapFactory.decodeStream(it, null, BitmapFactory.Options().apply { inSampleSize = sample }) }
                    ?: throw ShowError(IMAGE_BROKEN)
            }
        } catch (error: IOException) {
            throw ShowError(IMAGE_BROKEN)
        }
        val facts = listOf("原图 ${width}×${height}。")
        return Shown(ShownKind.IMAGE, picked.name, picked.sizeBytes, images = listOf(encode(bitmap, IMAGE_EDGE)), facts = facts)
    }

    // ---- 文字 ----

    private fun text(picked: Picked): Shown {
        val bytes = readBytes(picked, TEXT_READ_BYTES)
        val text = decodeText(bytes).replace("\u0000", "")
        val partial = picked.sizeBytes > bytes.size
        val facts = if (partial) listOf("文件很大，只读了开头的 ${humanSize(bytes.size.toLong())}。") else emptyList()
        return Shown(ShownKind.TEXT, picked.name, picked.sizeBytes, text = text, totalChars = text.length, facts = facts)
    }

    private fun document(picked: Picked): Shown {
        val bytes = readBytes(picked, SHOW_MAX_BYTES)
        val text = try {
            documentText(picked.name, bytes)
        } catch (error: DocumentError) {
            throw ShowError(error.message ?: "这个文件打不开。")
        }
        if (text.isBlank()) throw ShowError("这个文件里没有取出文字（可能只有图片）。")
        return Shown(ShownKind.DOCUMENT, picked.name, picked.sizeBytes, text = text, totalChars = text.length)
    }

    // ---- PDF ----

    private fun pdf(picked: Picked): Shown {
        val descriptor = resolver.openFileDescriptor(picked.uri, "r") ?: throw ShowError("这个 PDF 打不开。")
        val renderer = try {
            PdfRenderer(descriptor)
        } catch (error: SecurityException) {
            descriptor.close()
            throw ShowError("这个 PDF 加了密码，打不开。")
        } catch (error: IOException) {
            descriptor.close()
            throw ShowError("这个 PDF 打不开（可能坏了）。")
        }
        renderer.use {
            val count = renderer.pageCount
            if (count <= 0) throw ShowError("这个 PDF 里没有页面。")
            val take = minOf(count, PDF_PAGES)
            val images = (0 until take).map { index ->
                renderer.openPage(index).use { page ->
                    val scale = PDF_EDGE.toFloat() / maxOf(page.width, page.height)
                    val bitmap = Bitmap.createBitmap(
                        maxOf(1, (page.width * scale).toInt()), maxOf(1, (page.height * scale).toInt()), Bitmap.Config.ARGB_8888,
                    )
                    Canvas(bitmap).drawColor(Color.WHITE)
                    page.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY)
                    encode(bitmap, PDF_EDGE)
                }
            }
            val facts = listOf(if (take < count) "一共 $count 页，看的是前 $take 页。" else "一共 $count 页。")
            return Shown(ShownKind.PDF, picked.name, picked.sizeBytes, images = images, facts = facts)
        }
    }

    // ---- 视频 ----

    private fun video(picked: Picked): Shown {
        val retriever = MediaMetadataRetriever()
        try {
            retriever.setDataSource(context, picked.uri)
            val durationMs = retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull() ?: 0L
            val points = if (durationMs > 0) VIDEO_POINTS.map { (durationMs * it).toLong() } else listOf(0L)
            val frames = points.mapNotNull { ms ->
                retriever.getFrameAtTime(ms * 1000, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)?.let { encode(it, VIDEO_EDGE) }
            }
            if (frames.isEmpty()) throw ShowError("这段视频里取不出画面。")
            val length = if (durationMs > 0) "时长 ${formatDuration(durationMs / 1000.0)}，" else ""
            val facts = listOf("${length}按先后抽了 ${frames.size} 帧（只看画面，听不到声音）。")
            return Shown(ShownKind.VIDEO, picked.name, picked.sizeBytes, images = frames, facts = facts)
        } finally {
            try {
                retriever.release()
            } catch (_: Exception) {
            }
        }
    }

    // ---- 小工具 ----

    private fun open(picked: Picked): InputStream =
        resolver.openInputStream(picked.uri) ?: throw ShowError("这个文件打不开。")

    private fun readBytes(picked: Picked, max: Long): ByteArray = open(picked).use { input ->
        val out = ByteArrayOutputStream()
        val chunk = ByteArray(64 * 1024)
        var total = 0L
        while (total < max) {
            val n = input.read(chunk, 0, minOf(chunk.size.toLong(), max - total).toInt())
            if (n < 0) break
            out.write(chunk, 0, n)
            total += n
        }
        out.toByteArray()
    }

    /** 缩到最长边不超过 [edge]，存成 JPEG，再编码成发给模型的样子。 */
    private fun encode(bitmap: Bitmap, edge: Int): LlmImage {
        val longest = maxOf(bitmap.width, bitmap.height)
        val scaled = if (longest > edge) {
            val scale = edge.toFloat() / longest
            Bitmap.createScaledBitmap(bitmap, maxOf(1, (bitmap.width * scale).toInt()), maxOf(1, (bitmap.height * scale).toInt()), true)
        } else {
            bitmap
        }
        val out = ByteArrayOutputStream()
        // 透明的地方（PNG）垫上白底，不然 JPEG 里是黑的
        val opaque = if (scaled.hasAlpha()) {
            Bitmap.createBitmap(scaled.width, scaled.height, Bitmap.Config.ARGB_8888).also { canvas ->
                Canvas(canvas).apply {
                    drawColor(Color.WHITE)
                    drawBitmap(scaled, 0f, 0f, null)
                }
            }
        } else {
            scaled
        }
        opaque.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)
        return LlmImage("image/jpeg", Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP))
    }

    private companion object {
        /** 图片发给看图模型时的最长边（像素） */
        const val IMAGE_EDGE = 1280
        const val PDF_EDGE = 1280
        const val VIDEO_EDGE = 768
        const val PDF_PAGES = 4
        val VIDEO_POINTS = listOf(0.1, 0.35, 0.6, 0.85)
        const val JPEG_QUALITY = 85
        const val IMAGE_BROKEN = "这张图片打不开（格式不认得，或者坏了）。"

        /** 文字类文件最多读多少字节 */
        const val TEXT_READ_BYTES = 2L * 1024 * 1024
    }
}
