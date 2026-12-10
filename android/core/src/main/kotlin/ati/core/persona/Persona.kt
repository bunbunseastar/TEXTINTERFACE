package ati.core.persona

import ati.core.agent.Naming
import ati.core.agent.readResource
import java.io.File
import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.nio.charset.CodingErrorAction

/*
 * 读取用户维护的角色资料（照电脑版的 core/character 重写）。
 *
 * 人设的写法和电脑版是同一种文件，电脑上写好的可以直接拿到手机上用：
 *
 *     persona.toml         名字和称呼（可选）：她叫什么、怎么称呼用户、代词
 *     identity.md          核心人格：她是谁、性格、说话习惯。放在系统提示词的最前面（必须有）
 *     biography.md         角色经历（可选）
 *     relationships.md     关系（可选）
 *     world.md             世界观（可选）
 *     lore.md              资料库（可选）：不全文发送，按话题想起其中几条（见 Lore.kt）
 *
 * 这里**只读，从不写**，也不会替用户补充任何设定：某个文件没有提供，就如实记为「没有提供」，
 * 对应的内容不会出现在给模型的上下文里。
 */

const val IDENTITY_FILE = "identity.md"
const val PERSONA_FILE = "persona.toml"
const val LORE_FILE = "lore.md"

/** 可选的设定文件：文件名 → 中文名称。每次请求都全文附上。 */
val OPTIONAL_FILES: List<Pair<String, String>> = listOf(
    "biography.md" to "角色经历",
    "relationships.md" to "关系",
    "world.md" to "世界观",
)

/** 手机版认识的全部人设文件名。 */
val PERSONA_FILES: List<String> = listOf(PERSONA_FILE, IDENTITY_FILE) + OPTIONAL_FILES.map { it.first } + LORE_FILE

/** 单个设定文件的长度上限（字符）。超过时拒绝，而不是悄悄截断。 */
const val MAX_FILE_CHARS = 200_000

/** 随程序带的示例人设的名字。 */
const val EXAMPLE_ID = "example"

/** 角色资料缺失或不合法。 */
class PersonaError(message: String) : Exception(message)

/** persona.toml：名字和称呼。每一项都可以不写，不写时用默认的。 */
data class PersonaInfo(
    /** 她叫什么（提示词里的简短叫法） */
    val name: String? = null,
    /** 说到她时用的代词：她 / 他 / 它…… */
    val pronoun: String? = null,
    /** 她怎么称呼用户 */
    val userName: String? = null,
    /** 她记下的记忆里，她自己写成什么 */
    val selfName: String? = null,
    /** 写了、但手机版现在还用不上的项（例如电脑版的 growth）。只是告诉用户，不报错。 */
    val unused: List<String> = emptyList(),
)

/** 一个角色的全部资料。内容与文件逐字一致（只去掉首尾空白）。 */
data class CharacterProfile(
    val characterId: String,
    val identity: String? = null,
    /** biography.md、relationships.md、world.md 里提供了的：文件名 → 内容 */
    val documents: Map<String, String> = emptyMap(),
    val lore: String? = null,
    val persona: PersonaInfo? = null,
) {
    /** 提示词里的称呼。persona.toml 没写的：名字用 [fallbackName]，代词用「她」。 */
    fun naming(fallbackName: String = characterId): Naming {
        val info = persona ?: PersonaInfo()
        return Naming(
            name = info.name ?: fallbackName,
            userName = info.userName ?: "用户",
            pronoun = info.pronoun ?: "她",
            selfName = info.selfName ?: "我",
        )
    }

    /** 已经提供的文件名。 */
    val provided: List<String>
        get() = PERSONA_FILES.filter { name ->
            when (name) {
                PERSONA_FILE -> persona != null
                IDENTITY_FILE -> identity != null
                LORE_FILE -> lore != null
                else -> name in documents
            }
        }

    val missing: List<String> get() = PERSONA_FILES - provided.toSet()
}

/**
 * 读一个人设。[read] 按文件名给出原文（没有这个文件时给 null）。
 * 文件写得不对（太长、persona.toml 格式不对）时抛 [PersonaError]。
 */
fun loadCharacter(characterId: String, read: (String) -> String?): CharacterProfile {
    fun text(name: String): String? {
        val raw = read(name) ?: return null
        return cleanText(raw, name)
    }

    val documents = LinkedHashMap<String, String>()
    for ((name, _) in OPTIONAL_FILES) text(name)?.let { documents[name] = it }
    return CharacterProfile(
        characterId = characterId,
        identity = text(IDENTITY_FILE),
        documents = documents,
        lore = text(LORE_FILE),
        persona = read(PERSONA_FILE)?.let { parsePersona(it) },
    )
}

/** 从一个文件夹里读人设（用户导入的那一份）。 */
fun loadCharacterFrom(directory: File, characterId: String): CharacterProfile = loadCharacter(characterId) { name ->
    val file = File(directory, name)
    if (!file.isFile) null else decodeUtf8(file.readBytes(), name)
}

/** 随程序带的示例人设。 */
fun loadExampleCharacter(): CharacterProfile =
    loadCharacter(EXAMPLE_ID) { name -> readResource("ati/characters/$EXAMPLE_ID/$name") }

/** 示例人设里某一个文件的原文（给用户当写法的参考）。示例里没有这个文件时返回 null。 */
fun exampleFileText(name: String): String? =
    if (name in PERSONA_FILES) readResource("ati/characters/$EXAMPLE_ID/$name") else null

/** 设定文件的原文收拾一下：统一换行、去掉首尾空白。只有空白时算没有提供。太长时报错。 */
fun cleanText(raw: String, name: String): String? {
    val text = raw.removePrefix("﻿")
    if (text.length > MAX_FILE_CHARS) {
        throw PersonaError("$name 太长了（${text.length} 个字符，上限 $MAX_FILE_CHARS）")
    }
    return text.replace("\r\n", "\n").replace("\r", "\n").trim().ifEmpty { null }
}

/** 按 UTF-8 读出文字。不是 UTF-8 时报错（不猜别的编码，免得读成乱码还当了真）。 */
fun decodeUtf8(bytes: ByteArray, name: String): String {
    val decoder = Charsets.UTF_8.newDecoder()
        .onMalformedInput(CodingErrorAction.REPORT)
        .onUnmappableCharacter(CodingErrorAction.REPORT)
    return try {
        decoder.decode(ByteBuffer.wrap(bytes)).toString()
    } catch (_: CharacterCodingException) {
        throw PersonaError("$name 不是 UTF-8 编码的文字文件（在电脑上用记事本另存为 UTF-8 再试）")
    }
}

/** 解析 persona.toml。格式不对时抛 [PersonaError]。 */
fun parsePersona(raw: String): PersonaInfo {
    val root = try {
        parseTomlRoot(raw.removePrefix("﻿"))
    } catch (error: TomlError) {
        throw PersonaError("$PERSONA_FILE 写得不对：${error.message}")
    }
    val unused = ArrayList<String>(root.tables)

    fun field(key: String, maxLength: Int): String? {
        if (key !in root.values) return null
        val value = root.values[key] as? String
            ?: throw PersonaError("$PERSONA_FILE 写得不对：$key 要写成用引号括起来的文字")
        val text = value.trim()
        if (text.isEmpty()) throw PersonaError("$PERSONA_FILE 写得不对：$key 不能是空的（不想写就把这一行删掉）")
        if (text.codePointCount(0, text.length) > maxLength) {
            throw PersonaError("$PERSONA_FILE 写得不对：$key 太长了（最多 $maxLength 个字）")
        }
        return text
    }

    val userName = field("user_name", 20)
    // 提示词是对她说的话，「你」指的是她自己。称呼用户写成「你」，「你说累了」就成了说她自己
    if (userName == "你" || userName == "您") {
        throw PersonaError("$PERSONA_FILE 写得不对：user_name 不能写「你」——提示词里的「你」指的是她自己。写你的名字或昵称")
    }
    val info = PersonaInfo(
        name = field("name", 30),
        pronoun = field("pronoun", 4),
        userName = userName,
        selfName = field("self_name", 20),
    )
    for (key in root.values.keys) if (key !in KNOWN_KEYS) unused.add(key)
    return info.copy(unused = unused)
}

private val KNOWN_KEYS = setOf("name", "pronoun", "user_name", "self_name")

// ---- 一个只够读 persona.toml 的 TOML 读法 ----

internal class TomlError(message: String) : Exception(message)

/** 最外层的「键 = 值」，和文件里出现过的表名（表里面的内容不读）。 */
internal class TomlRoot(val values: Map<String, Any?>, val tables: List<String>)

/**
 * 读 TOML 最外层的「键 = 值」。值认文字（双引号、单引号）、true/false 和数字；别的写法原样当作文字收下。
 * 遇到 `[表名]` 以后的内容属于那张表：只记下表名，里面不读——手机版现在只用最外层那几项。
 */
internal fun parseTomlRoot(text: String): TomlRoot {
    val values = LinkedHashMap<String, Any?>()
    val tables = ArrayList<String>()
    var inTable = false
    for ((index, rawLine) in text.replace("\r\n", "\n").replace("\r", "\n").split("\n").withIndex()) {
        val line = rawLine.trim()
        if (line.isEmpty() || line.startsWith("#")) continue
        if (line.startsWith("[")) {
            inTable = true
            val name = line.trimStart('[').substringBefore(']').trim()
            if (name.isNotEmpty() && name.substringBefore('.') !in tables) tables.add(name.substringBefore('.'))
            continue
        }
        if (inTable) continue
        val where = "第 ${index + 1} 行"
        val equals = line.indexOf('=')
        if (equals <= 0) throw TomlError("$where 看不懂（应该是「名字 = \"内容\"」）")
        val key = line.substring(0, equals).trim().trim('"', '\'')
        if (key.isEmpty()) throw TomlError("$where 等号左边没有名字")
        if (key in values) throw TomlError("$where 的 $key 写了两次")
        values[key] = readTomlValue(line.substring(equals + 1).trim(), where)
    }
    return TomlRoot(values, tables)
}

private fun readTomlValue(text: String, where: String): Any? {
    if (text.isEmpty()) throw TomlError("$where 等号右边没有内容")
    if (text.startsWith("\"\"\"") || text.startsWith("'''")) throw TomlError("$where 用了多行文字的写法，这里只认写在一行里的")
    if (text[0] == '"') {
        val out = StringBuilder()
        var pos = 1
        while (true) {
            if (pos >= text.length) throw TomlError("$where 的引号没有合上")
            val ch = text[pos++]
            when (ch) {
                '"' -> {
                    requireOnlyComment(text.substring(pos), where)
                    return out.toString()
                }
                '\\' -> {
                    if (pos >= text.length) throw TomlError("$where 的引号没有合上")
                    when (val escape = text[pos++]) {
                        '"' -> out.append('"')
                        '\\' -> out.append('\\')
                        'n' -> out.append('\n')
                        't' -> out.append('\t')
                        'r' -> out.append('\r')
                        'u', 'U' -> {
                            val length = if (escape == 'u') 4 else 8
                            val code = text.substring(pos, minOf(text.length, pos + length)).toIntOrNull(16)
                            if (pos + length > text.length || code == null || !Character.isValidCodePoint(code)) {
                                throw TomlError("$where 里的 \\$escape 后面要跟 $length 位十六进制数")
                            }
                            out.appendCodePoint(code)
                            pos += length
                        }
                        else -> throw TomlError("$where 里有不认识的写法「\\$escape」")
                    }
                }
                else -> out.append(ch)
            }
        }
    }
    if (text[0] == '\'') {
        val end = text.indexOf('\'', 1)
        if (end < 0) throw TomlError("$where 的引号没有合上")
        requireOnlyComment(text.substring(end + 1), where)
        return text.substring(1, end)
    }
    val bare = text.substringBefore('#').trim()
    return when {
        bare == "true" -> true
        bare == "false" -> false
        bare.toLongOrNull() != null -> bare.toLong()
        bare.toDoubleOrNull() != null -> bare.toDouble()
        else -> RawToml(bare)
    }
}

/** 这里读不懂、也用不上的值（数组、日期之类）：收下，不当文字用。 */
internal data class RawToml(val text: String)

private fun requireOnlyComment(rest: String, where: String) {
    val tail = rest.trim()
    if (tail.isNotEmpty() && !tail.startsWith("#")) throw TomlError("$where 引号后面多出了别的内容")
}
