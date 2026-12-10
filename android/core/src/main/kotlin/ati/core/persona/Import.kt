package ati.core.persona

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.nio.charset.Charset
import java.util.zip.ZipInputStream

/*
 * 把用户挑的文件认成人设文件（手机版特有：电脑上是直接放进文件夹，手机上要从「文件」里挑）。
 *
 * 用户可以一次挑好几个文件，也可以挑一个 zip 压缩包。这里只做三件事：
 * 认名字（identity.md、persona.toml……，手机下载时被改成「identity(1).md」的也认）、
 * 检查内容（是不是 UTF-8 的文字、有没有超长、persona.toml 写得对不对）、
 * 说清楚哪些收下了、哪些没收、为什么。
 *
 * 收下的文件原样保存（一个字节都不改）。不认识的文件不保存。这里不碰磁盘，存到哪儿由调用的人决定。
 */

/** 用户挑的一个文件：名字和内容。 */
class Incoming(val name: String, val bytes: ByteArray)

/** 没有收下的一个文件，以及原因（给用户看的话）。 */
data class Rejected(val name: String, val reason: String)

class ImportResult(
    /** 收下的：人设文件的标准名字 → 原样的内容 */
    val accepted: Map<String, ByteArray>,
    val rejected: List<Rejected>,
)

/** 单个文件最多这么大（字节）。20 万字的中文大约 60 万字节。 */
const val MAX_IMPORT_FILE_BYTES = 1024 * 1024

/** 一个压缩包里最多看这么多个文件 */
const val MAX_ZIP_ENTRIES = 200

private val COPY_SUFFIX = Regex("(\\s*[(（]\\d+[)）]|\\s*-\\s*副本|\\s+copy|[-_]\\d+)+$", RegexOption.IGNORE_CASE)

/**
 * 这个文件名是哪一个人设文件。不认识时返回 null。
 * 不看前面的文件夹；不分大小写；「identity(1).md」「identity - 副本.md」「identity.md.txt」这类被系统改过的名字也认。
 */
fun matchPersonaFile(displayName: String): String? {
    var name = displayName.replace('\\', '/').substringAfterLast('/').trim().lowercase()
    if (name.endsWith(".txt") && (name.endsWith(".md.txt") || name.endsWith(".toml.txt"))) name = name.removeSuffix(".txt")
    val dot = name.lastIndexOf('.')
    if (dot <= 0) return null
    val stem = COPY_SUFFIX.replace(name.substring(0, dot).trim(), "").trim()
    val candidate = stem + name.substring(dot)
    return PERSONA_FILES.firstOrNull { it == candidate }
}

private fun isZip(file: Incoming): Boolean {
    val bytes = file.bytes
    val magic = bytes.size >= 4 && bytes[0] == 'P'.code.toByte() && bytes[1] == 'K'.code.toByte() &&
        bytes[2] == 3.toByte() && bytes[3] == 4.toByte()
    return magic || file.name.lowercase().endsWith(".zip")
}

/** 压缩包里的文件名可能用的编码：先按 UTF-8，不行再按中文 Windows 自带压缩用的 GBK。 */
private val ZIP_NAME_CHARSETS: List<Charset> =
    listOfNotNull(Charsets.UTF_8, runCatching { Charset.forName("GBK") }.getOrNull())

/** 把压缩包里的文件一个个拿出来。太大的不读完，只读到超过上限为止（下一步会拒绝它）。 */
private fun unzip(file: Incoming, rejected: MutableList<Rejected>): List<Incoming> {
    for (charset in ZIP_NAME_CHARSETS) {
        val notes = ArrayList<Rejected>()
        try {
            val files = readZip(file, charset, notes)
            rejected.addAll(notes)
            return files
        } catch (_: IllegalArgumentException) {
            // 文件名不是这种编码：换一种再试
            continue
        } catch (_: IOException) {
            rejected.add(Rejected(file.name, "压缩包打不开（可能坏了，或者加了密码）"))
            return emptyList()
        }
    }
    rejected.add(Rejected(file.name, "压缩包里的文件名读不出来"))
    return emptyList()
}

private fun readZip(file: Incoming, charset: Charset, rejected: MutableList<Rejected>): List<Incoming> {
    val out = ArrayList<Incoming>()
    ZipInputStream(ByteArrayInputStream(file.bytes), charset).use { zip ->
        var seen = 0
        while (true) {
            val entry = zip.nextEntry ?: break
            if (entry.isDirectory) continue
            val name = entry.name
            // 苹果电脑打的包里带的附属文件，不是用户写的
            if (name.startsWith("__MACOSX/") || name.substringAfterLast('/').startsWith("._")) continue
            if (++seen > MAX_ZIP_ENTRIES) {
                rejected.add(Rejected(file.name, "压缩包里的文件太多，只看了前 $MAX_ZIP_ENTRIES 个"))
                break
            }
            // 名字都不认识的就不用读内容了
            if (matchPersonaFile(name) == null) {
                rejected.add(Rejected(name, UNKNOWN_NAME))
                continue
            }
            val buffer = ByteArrayOutputStream()
            val chunk = ByteArray(16 * 1024)
            while (buffer.size() <= MAX_IMPORT_FILE_BYTES) {
                val count = zip.read(chunk)
                if (count < 0) break
                buffer.write(chunk, 0, count)
            }
            out.add(Incoming(name, buffer.toByteArray()))
        }
        if (seen == 0) rejected.add(Rejected(file.name, "压缩包是空的，或者不是 zip 格式"))
    }
    return out
}

private const val UNKNOWN_NAME = "不认识的文件名（不是人设文件）"

/**
 * 把用户挑的文件认一遍。压缩包会被打开来看里面的文件。
 * 同一个人设文件出现了两次，只收第一次的。
 */
fun sortPersonaFiles(incoming: List<Incoming>): ImportResult {
    val accepted = LinkedHashMap<String, ByteArray>()
    val rejected = ArrayList<Rejected>()

    val files = ArrayList<Incoming>()
    for (file in incoming) {
        if (isZip(file)) files.addAll(unzip(file, rejected)) else files.add(file)
    }

    for (file in files) {
        val known = matchPersonaFile(file.name)
        if (known == null) {
            rejected.add(Rejected(file.name, UNKNOWN_NAME))
            continue
        }
        if (known in accepted) {
            rejected.add(Rejected(file.name, "和前面的 $known 重复了，只收了前一个"))
            continue
        }
        if (file.bytes.size > MAX_IMPORT_FILE_BYTES) {
            rejected.add(Rejected(file.name, "太大了（上限是 ${MAX_IMPORT_FILE_BYTES / 1024} KB）"))
            continue
        }
        val problem = try {
            val text = decodeUtf8(file.bytes, known)
            when {
                cleanText(text, known) == null -> "是空的"
                known == PERSONA_FILE -> {
                    parsePersona(text)
                    null
                }
                else -> null
            }
        } catch (error: PersonaError) {
            error.message ?: "读不了"
        }
        if (problem != null) {
            rejected.add(Rejected(file.name, problem))
            continue
        }
        accepted[known] = file.bytes
    }
    return ImportResult(accepted, rejected)
}
