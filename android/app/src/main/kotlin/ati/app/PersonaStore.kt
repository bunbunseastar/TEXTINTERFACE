package ati.app

import android.content.ContentResolver
import android.net.Uri
import android.provider.OpenableColumns
import ati.core.log.Logger
import ati.core.persona.CharacterProfile
import ati.core.persona.Incoming
import ati.core.persona.PERSONA_FILES
import ati.core.persona.PersonaError
import ati.core.persona.Rejected
import ati.core.persona.loadCharacterFrom
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException

/**
 * 用户自己导入的人设，存在应用私有目录的 files/characters/mine/ 里。
 *
 * 文件和电脑版的是同一种，原样保存，程序只读不改。
 * 别的应用读不到这里；系统的备份和换机搬家也不带它。
 * 人设的内容不进日志：日志里只有文件名和大小。
 */
class PersonaStore(filesDir: File, private val log: Logger) {

    val directory = File(filesDir, "characters/$MINE")

    /** 现在存着哪些人设文件：名字和大小（字节）。 */
    fun files(): List<Pair<String, Long>> = PERSONA_FILES.mapNotNull { name ->
        File(directory, name).takeIf { it.isFile }?.let { name to it.length() }
    }

    val isEmpty: Boolean get() = files().isEmpty()

    /** 读出来。文件写得不对时抛 [PersonaError]。 */
    @Throws(PersonaError::class)
    fun load(): CharacterProfile = loadCharacterFrom(directory, MINE)

    /** 存下认过的文件（同名的盖掉原来的，别的不动）。 */
    @Throws(IOException::class)
    fun save(accepted: Map<String, ByteArray>) {
        if (accepted.isEmpty()) return
        if (!directory.isDirectory && !directory.mkdirs()) throw IOException("建不了存人设的文件夹")
        for ((name, bytes) in accepted) {
            require(name in PERSONA_FILES) { "不是人设文件" }
            // 先写到旁边再换上去：写到一半出事，原来的那份还在
            val temp = File(directory, "$name.tmp")
            temp.writeBytes(bytes)
            val target = File(directory, name)
            if (!temp.renameTo(target)) {
                target.delete()
                if (!temp.renameTo(target)) throw IOException("存不了 $name")
            }
        }
        log.info("存下了人设文件：" + accepted.entries.joinToString("、") { "${it.key}（${it.value.size} 字节）" })
    }

    /** 某一个人设文件现在的原文（给用户在编辑页里看、改）。没有这个文件、或者读不了时返回 null。 */
    fun read(name: String): String? {
        if (name !in PERSONA_FILES) return null
        val file = File(directory, name)
        if (!file.isFile) return null
        return try {
            file.readBytes().toString(Charsets.UTF_8).removePrefix("\uFEFF").replace("\r\n", "\n")
        } catch (_: IOException) {
            null
        }
    }

    /** 删掉某一个人设文件。 */
    fun delete(name: String) {
        if (name !in PERSONA_FILES) return
        if (File(directory, name).delete()) log.info("删掉了人设文件：$name")
    }

    /** 清掉导入的全部人设文件。 */
    fun clear() {
        val names = files().map { it.first }
        directory.listFiles()?.forEach { it.delete() }
        if (names.isNotEmpty()) log.info("清掉了导入的人设文件：${names.joinToString("、")}")
    }

    companion object {
        const val MINE = "mine"

        /** 挑的单个文件最多读这么大（字节）。压缩包会比单个人设文件大。 */
        const val MAX_PICK_BYTES = 16 * 1024 * 1024

        /**
         * 把用户挑的文件读出来（名字和内容）。可能要等（文件可能在网盘上），不要在主线程里调。
         * 读不了、太大的记在第二个列表里。
         */
        fun readPicked(resolver: ContentResolver, uris: List<Uri>): Pair<List<Incoming>, List<Rejected>> {
            val files = ArrayList<Incoming>()
            val failed = ArrayList<Rejected>()
            for ((index, uri) in uris.withIndex()) {
                val name = displayName(resolver, uri) ?: "第 ${index + 1} 个文件"
                try {
                    val bytes = resolver.openInputStream(uri)?.use { stream ->
                        val out = ByteArrayOutputStream()
                        val chunk = ByteArray(64 * 1024)
                        while (out.size() <= MAX_PICK_BYTES) {
                            val count = stream.read(chunk)
                            if (count < 0) break
                            out.write(chunk, 0, count)
                        }
                        out.toByteArray()
                    }
                    when {
                        bytes == null -> failed.add(Rejected(name, "打不开"))
                        bytes.size > MAX_PICK_BYTES -> failed.add(Rejected(name, "太大了"))
                        else -> files.add(Incoming(name, bytes))
                    }
                } catch (_: IOException) {
                    failed.add(Rejected(name, "读不了"))
                } catch (_: SecurityException) {
                    failed.add(Rejected(name, "系统不让读这个文件"))
                }
            }
            return files to failed
        }

        private fun displayName(resolver: ContentResolver, uri: Uri): String? = try {
            resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
                if (cursor.moveToFirst() && !cursor.isNull(0)) cursor.getString(0) else null
            }
        } catch (_: RuntimeException) {
            null
        } ?: uri.lastPathSegment?.substringAfterLast('/')
    }
}
