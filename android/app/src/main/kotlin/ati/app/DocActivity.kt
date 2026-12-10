package ati.app

import android.app.Activity
import android.os.Bundle

/**
 * 看一份随程序带的说明（使用说明、已知问题）。原文是工程 `docs/guide/` 里的 Markdown，打包时放进安装包；
 * 这里只认最简单的几样写法（标题、列表、加粗），其余照原样显示。
 */
class DocActivity : Activity() {

    private val app: AtiApp get() = application as AtiApp

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val name = intent.getStringExtra(EXTRA_NAME)?.takeIf { it in DOCS } ?: GUIDE
        val title = getString(if (name == KNOWN_ISSUES) R.string.about_known else R.string.about_guide)
        val (page, content) = settingsPage(title)
        setContentView(page)

        val text = try {
            assets.open(name).use { it.readBytes().toString(Charsets.UTF_8) }
        } catch (error: java.io.IOException) {
            app.logs.logger("ati.ui").warning("说明 $name 读不出来", error)
            null
        }
        if (text == null) {
            content.addView(textLine(getString(R.string.doc_missing), 14f, R.color.ati_warn))
            return
        }
        for (block in docBlocks(text)) {
            when (block.kind) {
                DocBlock.Kind.TITLE -> continue // 页面顶上已经有标题了
                DocBlock.Kind.HEADING -> {
                    content.addView(spacer(18))
                    content.addView(textLine(block.text, 16f, R.color.ati_text))
                    content.addView(spacer(4))
                }
                DocBlock.Kind.ITEM -> content.addView(textLine("· " + block.text, 14f, R.color.ati_dim))
                DocBlock.Kind.TEXT -> content.addView(textLine(block.text, 14f, R.color.ati_dim))
                DocBlock.Kind.GAP -> content.addView(spacer(8))
            }
        }
    }

    companion object {
        const val EXTRA_NAME = "doc"
        const val GUIDE = "USER_GUIDE.md"
        const val KNOWN_ISSUES = "KNOWN_ISSUES.md"
        private val DOCS = setOf(GUIDE, KNOWN_ISSUES)
    }
}

/** 说明里的一块：标题、小标题、列表里的一条、一段字、空行。 */
internal data class DocBlock(val kind: Kind, val text: String = "") {
    enum class Kind { TITLE, HEADING, ITEM, TEXT, GAP }
}

/** 把一份简单的 Markdown 拆成一块一块（去掉加粗和代码的记号）。相邻的空行只留一个。 */
internal fun docBlocks(markdown: String): List<DocBlock> {
    val blocks = ArrayList<DocBlock>()
    for (raw in markdown.lines()) {
        val line = raw.trimEnd()
        val block = when {
            line.isBlank() -> DocBlock(DocBlock.Kind.GAP)
            line.startsWith("# ") -> DocBlock(DocBlock.Kind.TITLE, plain(line.removePrefix("# ")))
            line.startsWith("#") -> DocBlock(DocBlock.Kind.HEADING, plain(line.trimStart('#').trim()))
            line.trimStart().startsWith("- ") -> DocBlock(DocBlock.Kind.ITEM, plain(line.trimStart().removePrefix("- ")))
            else -> DocBlock(DocBlock.Kind.TEXT, plain(line.trim()))
        }
        if (block.kind == DocBlock.Kind.GAP && (blocks.isEmpty() || blocks.last().kind == DocBlock.Kind.GAP)) continue
        blocks.add(block)
    }
    while (blocks.isNotEmpty() && blocks.last().kind == DocBlock.Kind.GAP) blocks.removeAt(blocks.size - 1)
    return blocks
}

private fun plain(text: String): String = text.replace("**", "").replace("`", "")
