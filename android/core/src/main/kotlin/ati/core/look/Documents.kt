package ati.core.look

import java.io.ByteArrayInputStream
import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.nio.charset.Charset
import java.nio.charset.CodingErrorAction
import java.util.zip.ZipInputStream

/*
 * 「给她看」的文件：认种类，从文字类文件和 Word / PPT / Excel / 电子书里取出文字（B1）。
 *
 * 都是纯 Kotlin、只用 Java 自带的东西，不加依赖：这几种新格式其实是 zip 包着几份 XML，
 * 按格式的约定找到放正文的那几份，把标签去掉留下文字。老的 doc / ppt / xls 是另一种格式，不认。
 * PDF、图片、视频由 app 层用安卓自带的东西画成图片、抽帧（见 app 的 ShowReader）。
 *
 * 防着坏文件：解压出来的总量、文件个数都有上限，超了就只取已经读到的。
 */

/** 一个文件最大多少字节（超过的不收） */
const val SHOW_MAX_BYTES = 50L * 1024 * 1024

/** 从 zip 里最多解压出多少字节 */
private const val UNZIP_MAX_BYTES = 40L * 1024 * 1024

/** zip 里最多看多少个文件 */
private const val UNZIP_MAX_ENTRIES = 2000

private val IMAGE_EXT = setOf("jpg", "jpeg", "png", "webp", "gif", "bmp", "heic", "heif")
private val VIDEO_EXT = setOf("mp4", "m4v", "mov", "3gp", "webm", "mkv", "avi")
private val TEXT_EXT = setOf(
    "txt", "md", "markdown", "csv", "tsv", "json", "xml", "html", "htm", "log", "ini", "toml", "yaml", "yml",
    "srt", "ass", "vtt", "lrc", "py", "kt", "java", "js", "ts", "c", "cpp", "h", "cs", "go", "rs", "sh", "bat", "sql", "css",
)
private val DOCUMENT_EXT = setOf("docx", "pptx", "xlsx", "epub")

/** 已知认不了、要直接告诉用户的 */
private val OLD_OFFICE_EXT = setOf("doc", "ppt", "xls", "wps")
private val AUDIO_EXT = setOf("mp3", "flac", "wav", "m4a", "aac", "ogg", "opus", "wma", "amr")

fun extensionOf(name: String): String = name.substringAfterLast('.', "").lowercase()

/** 认种类：先看扩展名，没有扩展名再看系统给的类型。认不了返回 null（原因见 [whyNotShown]）。 */
fun kindOf(name: String, mime: String?): ShownKind? {
    val ext = extensionOf(name)
    when (ext) {
        in IMAGE_EXT -> return ShownKind.IMAGE
        in VIDEO_EXT -> return ShownKind.VIDEO
        in TEXT_EXT -> return ShownKind.TEXT
        in DOCUMENT_EXT -> return ShownKind.DOCUMENT
        "pdf" -> return ShownKind.PDF
        in OLD_OFFICE_EXT, in AUDIO_EXT -> return null
    }
    val type = mime?.lowercase() ?: return null
    return when {
        type.startsWith("image/") -> ShownKind.IMAGE
        type.startsWith("video/") -> ShownKind.VIDEO
        type == "application/pdf" -> ShownKind.PDF
        type.startsWith("text/") || type == "application/json" -> ShownKind.TEXT
        type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document" -> ShownKind.DOCUMENT
        type == "application/vnd.openxmlformats-officedocument.presentationml.presentation" -> ShownKind.DOCUMENT
        type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" -> ShownKind.DOCUMENT
        type == "application/epub+zip" -> ShownKind.DOCUMENT
        else -> null
    }
}

/** 认不了的时候给用户看的一句话。 */
fun whyNotShown(name: String, mime: String?): String {
    val ext = extensionOf(name)
    val type = mime?.lowercase() ?: ""
    return when {
        ext in AUDIO_EXT || type.startsWith("audio/") -> "她现在还听不了声音文件。"
        ext in OLD_OFFICE_EXT -> "老的 .$ext 格式认不了：在电脑上另存为 .${ext.take(3)}x（或 PDF）再给她看。"
        else -> "这种文件（${if (ext.isEmpty()) type.ifEmpty { "不知道是什么" } else ".$ext"}）她还看不了。能看的：图片、视频、PDF、文字文件、Word / PPT / Excel（新格式）、电子书（epub）。"
    }
}

/** 把字节当文字读：有 BOM 照 BOM；能按 UTF-8 读通就用 UTF-8，不然按 GB18030（中文 Windows 上存的文字常是这种）。 */
fun decodeText(bytes: ByteArray): String {
    if (bytes.size >= 3 && bytes[0] == 0xEF.toByte() && bytes[1] == 0xBB.toByte() && bytes[2] == 0xBF.toByte()) {
        return String(bytes, 3, bytes.size - 3, Charsets.UTF_8)
    }
    if (bytes.size >= 2 && bytes[0] == 0xFF.toByte() && bytes[1] == 0xFE.toByte()) return String(bytes, 2, bytes.size - 2, Charsets.UTF_16LE)
    if (bytes.size >= 2 && bytes[0] == 0xFE.toByte() && bytes[1] == 0xFF.toByte()) return String(bytes, 2, bytes.size - 2, Charsets.UTF_16BE)
    strict(bytes, Charsets.UTF_8)?.let { return it }
    val gb = runCatching { Charset.forName("GB18030") }.getOrNull()
    return if (gb != null) String(bytes, gb) else String(bytes, Charsets.UTF_8)
}

/** 严格按 [charset] 读；读不通返回 null。末尾可能正好截在一个字的中间（只读了开头一段时），去掉最后几个字节再试。 */
private fun strict(bytes: ByteArray, charset: Charset): String? {
    for (cut in 0..3) {
        val length = bytes.size - cut
        if (length <= 0) break
        try {
            return charset.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(bytes, 0, length)).toString()
        } catch (_: CharacterCodingException) {
        }
    }
    return null
}

/** 文档读不了（坏了、加了密码、不是它说的格式）。message 可以给用户看。 */
class DocumentError(message: String) : Exception(message)

/** 从 Word / PPT / Excel / 电子书里取出文字。 */
fun documentText(name: String, bytes: ByteArray): String {
    val parts = unzip(bytes)
    if (parts.isEmpty()) throw DocumentError("这个文件打不开（可能坏了，或者加了密码）。")
    val text = when (extensionOf(name)) {
        "docx" -> docxText(parts)
        "pptx" -> pptxText(parts)
        "xlsx" -> xlsxText(parts)
        "epub" -> epubText(parts)
        else -> guessText(parts)
    }
    return tidy(text)
}

/** 解压：只留 XML / HTML 这些文字的部分（图片不要），有总量和个数的上限。 */
internal fun unzip(bytes: ByteArray): Map<String, String> {
    val out = LinkedHashMap<String, String>()
    var total = 0L
    var entries = 0
    try {
        ZipInputStream(ByteArrayInputStream(bytes)).use { zip ->
            while (true) {
                val entry = zip.nextEntry ?: break
                if (++entries > UNZIP_MAX_ENTRIES) break
                val path = entry.name
                if (entry.isDirectory || !path.lowercase().let { p -> p.endsWith(".xml") || p.endsWith(".xhtml") || p.endsWith(".html") || p.endsWith(".htm") || p.endsWith(".opf") || p.endsWith(".rels") }) continue
                val buffer = java.io.ByteArrayOutputStream()
                val chunk = ByteArray(16 * 1024)
                while (true) {
                    val n = zip.read(chunk)
                    if (n < 0) break
                    total += n
                    if (total > UNZIP_MAX_BYTES) return out
                    buffer.write(chunk, 0, n)
                }
                out[path] = decodeText(buffer.toByteArray())
            }
        }
    } catch (_: java.util.zip.ZipException) {
        // 坏了的部分不要，已经读到的照用
    } catch (_: java.io.EOFException) {
    }
    return out
}

private fun docxText(parts: Map<String, String>): String {
    val xml = parts["word/document.xml"] ?: throw DocumentError("这个 Word 文件里没有找到正文。")
    return paragraphs(xml, paragraphTag = "w:p", textTag = "w:t", tabTag = "w:tab")
}

private fun pptxText(parts: Map<String, String>): String {
    val slides = parts.keys.mapNotNull { key -> SLIDE.matchEntire(key)?.groupValues?.get(1)?.toIntOrNull()?.let { it to key } }
        .sortedBy { it.first }
    if (slides.isEmpty()) throw DocumentError("这个 PPT 里没有找到幻灯片。")
    return slides.joinToString("\n\n") { (number, key) ->
        "【第 $number 页】\n" + paragraphs(parts.getValue(key), paragraphTag = "a:p", textTag = "a:t", tabTag = null)
    }
}

private fun xlsxText(parts: Map<String, String>): String {
    val shared = parts["xl/sharedStrings.xml"]?.let { xml ->
        SI.findAll(xml).map { si -> TEXT_T.findAll(si.groupValues[1]).joinToString("") { unescape(it.groupValues[1]) } }.toList()
    }.orEmpty()
    val sheets = parts.keys.mapNotNull { key -> SHEET.matchEntire(key)?.groupValues?.get(1)?.toIntOrNull()?.let { it to key } }
        .sortedBy { it.first }
    if (sheets.isEmpty()) throw DocumentError("这个 Excel 里没有找到表格。")
    return sheets.joinToString("\n\n") { (number, key) ->
        val rows = ROW.findAll(parts.getValue(key)).map { row ->
            CELL.findAll(row.groupValues[1]).map { cell ->
                val attrs = cell.groupValues[1]
                val inner = cell.groupValues[2]
                val type = CELL_TYPE.find(attrs)?.groupValues?.get(1)
                val value = VALUE.find(inner)?.groupValues?.get(1)
                when (type) {
                    "s" -> value?.trim()?.toIntOrNull()?.let { shared.getOrNull(it) } ?: ""
                    "inlineStr" -> TEXT_T.findAll(inner).joinToString("") { unescape(it.groupValues[1]) }
                    else -> value?.let { unescape(it) } ?: ""
                }
            }.joinToString("\t").trimEnd()
        }.filter { it.isNotBlank() }.joinToString("\n")
        "【第 $number 张表】\n$rows"
    }
}

private fun epubText(parts: Map<String, String>): String {
    // 照 container.xml → .opf 的书脊顺序读；找不到就按文件名的顺序读全部正文
    val opfPath = parts["META-INF/container.xml"]?.let { FULL_PATH.find(it)?.groupValues?.get(1) }
    val opf = opfPath?.let { parts[it] }
    val ordered = if (opf != null && opfPath != null) {
        val base = opfPath.substringBeforeLast('/', "").let { if (it.isEmpty()) "" else "$it/" }
        val manifest = ITEM.findAll(opf).mapNotNull { item ->
            val attrs = item.groupValues[1]
            val id = ATTR_ID.find(attrs)?.groupValues?.get(1)
            val href = ATTR_HREF.find(attrs)?.groupValues?.get(1)
            if (id != null && href != null) id to (base + java.net.URLDecoder.decode(href, "UTF-8")) else null
        }.toMap()
        ITEMREF.findAll(opf).mapNotNull { manifest[it.groupValues[1]] }.toList()
    } else {
        emptyList()
    }
    val chapters = ordered.ifEmpty {
        parts.keys.filter { it.endsWith(".xhtml") || it.endsWith(".html") || it.endsWith(".htm") }.sorted()
    }.mapNotNull { parts[it] }
    if (chapters.isEmpty()) throw DocumentError("这本电子书里没有找到正文。")
    return chapters.joinToString("\n\n") { htmlText(it) }
}

private fun guessText(parts: Map<String, String>): String = parts.values.joinToString("\n") { stripTags(it) }

/** 按「段落标签」分段，只取「文字标签」里的字。 */
private fun paragraphs(xml: String, paragraphTag: String, textTag: String, tabTag: String?): String {
    val out = StringBuilder()
    val token = Regex("<(/?)($paragraphTag|$textTag${if (tabTag != null) "|$tabTag" else ""})(\\s[^>]*)?(/?)>|([^<]+)|<[^>]*>")
    var inText = false
    for (match in token.findAll(xml)) {
        val closing = match.groupValues[1] == "/"
        val tag = match.groupValues[2]
        val selfClosing = match.groupValues[4] == "/"
        val chars = match.groupValues[5]
        when {
            chars.isNotEmpty() -> if (inText) out.append(unescape(chars))
            tag == textTag -> inText = !closing && !selfClosing
            tag == paragraphTag -> if (closing) out.append('\n')
            tag == tabTag -> out.append('\t')
        }
    }
    return out.toString()
}

private val BLOCK_END = Regex("(?i)</(p|div|h[1-6]|li|tr|blockquote|section|article)>|<br\\s*/?>")

/** HTML 的正文：去掉 head、脚本和样式，块元素换行，留下文字。 */
internal fun htmlText(html: String): String {
    var body = Regex("(?is)<head[^>]*>.*?</head>").replace(html, "")
    body = Regex("(?is)<(script|style)[^>]*>.*?</\\1>").replace(body, "")
    body = BLOCK_END.replace(body, "\n")
    return stripTags(body)
}

private fun stripTags(xml: String): String = unescape(Regex("<[^>]*>").replace(xml, ""))

private val ENTITY = Regex("&(#x[0-9a-fA-F]+|#[0-9]+|amp|lt|gt|quot|apos|nbsp);")

internal fun unescape(text: String): String = ENTITY.replace(text) { m ->
    val name = m.groupValues[1]
    when {
        name == "amp" -> "&"
        name == "lt" -> "<"
        name == "gt" -> ">"
        name == "quot" -> "\""
        name == "apos" -> "'"
        name == "nbsp" -> " "
        name.startsWith("#x") -> name.drop(2).toIntOrNull(16)?.let { String(Character.toChars(it)) } ?: m.value
        else -> name.drop(1).toIntOrNull()?.let { String(Character.toChars(it)) } ?: m.value
    }
}

/** 每行去掉首尾空白，连着的空行并成一个。 */
internal fun tidy(text: String): String {
    val out = StringBuilder()
    var blank = 0
    for (raw in text.replace("\r\n", "\n").replace('\r', '\n').split('\n')) {
        val line = raw.trim()
        if (line.isEmpty()) {
            blank++
            continue
        }
        if (out.isNotEmpty()) out.append(if (blank > 0) "\n\n" else "\n")
        blank = 0
        out.append(line)
    }
    return out.toString()
}

private val SLIDE = Regex("ppt/slides/slide(\\d+)\\.xml")
private val SHEET = Regex("xl/worksheets/sheet(\\d+)\\.xml")
private val SI = Regex("(?s)<si>(.*?)</si>")
private val TEXT_T = Regex("(?s)<t(?:\\s[^>]*)?>(.*?)</t>")
private val ROW = Regex("(?s)<row[^>]*>(.*?)</row>")
private val CELL = Regex("(?s)<c(\\s[^>]*?)?(?:/>|>(.*?)</c>)")
private val CELL_TYPE = Regex("\\bt=\"([^\"]+)\"")
private val VALUE = Regex("(?s)<v>(.*?)</v>")
private val FULL_PATH = Regex("full-path=\"([^\"]+)\"")
private val ITEM = Regex("<item\\s([^>]*)/?>")
private val ITEMREF = Regex("<itemref\\s[^>]*idref=\"([^\"]+)\"")
private val ATTR_ID = Regex("\\bid=\"([^\"]+)\"")
private val ATTR_HREF = Regex("\\bhref=\"([^\"]+)\"")
