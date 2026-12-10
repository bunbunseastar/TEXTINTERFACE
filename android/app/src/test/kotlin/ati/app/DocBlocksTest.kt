package ati.app

import kotlin.test.Test
import kotlin.test.assertEquals

class DocBlocksTest {
    @Test
    fun `标题 小标题 列表 加粗 空行`() {
        val blocks = docBlocks("# 使用说明\n\n\n## 装上以后\n\n先点**允许**。\n- 第一条 `go_to_sleep`\n  - 缩进的一条\n\n")
        assertEquals(
            listOf(
                DocBlock(DocBlock.Kind.TITLE, "使用说明"),
                DocBlock(DocBlock.Kind.GAP),
                DocBlock(DocBlock.Kind.HEADING, "装上以后"),
                DocBlock(DocBlock.Kind.GAP),
                DocBlock(DocBlock.Kind.TEXT, "先点允许。"),
                DocBlock(DocBlock.Kind.ITEM, "第一条 go_to_sleep"),
                DocBlock(DocBlock.Kind.ITEM, "缩进的一条"),
            ),
            blocks,
        )
    }
}
