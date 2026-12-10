package ati.core.persona

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

private val SAMPLE = """
这是资料库。标题前面的说明不算条目。
- 这一条在标题之前，也不算。

## 喜欢的东西
- 最喜欢吃火锅，尤其是番茄锅底。
- 下雨天喜欢趴在窗边听雨声，
  一听就是一下午。
- 养过一盆薄荷，后来枯了。

## 我和阿树
- 阿树是小时候的邻居，一起在河边捉过蜻蜓。
- 阿树后来搬去了北方。

## 住的地方
- 住在海边的小城，冬天风很大。
""".trimIndent()

class LoreTest {
    private val lore = Lore(parseLore(SAMPLE))

    @Test
    fun `按标题和短横线拆成一条一条 写成几行的合成一条`() {
        val entries = parseLore(SAMPLE)
        assertEquals(6, entries.size)
        assertEquals(LoreEntry("喜欢的东西", "最喜欢吃火锅，尤其是番茄锅底。"), entries[0])
        assertEquals("下雨天喜欢趴在窗边听雨声， 一听就是一下午。", entries[1].text)
        assertEquals("我和阿树", entries[3].section)
        assertEquals(emptyList(), parseLore(null))
        assertEquals(emptyList(), parseLore(""))
        assertEquals(emptyList(), parseLore("- 没有标题的不算"))
        assertEquals(1, parseLore("## 甲\r\n- 一\r\n").size)
    }

    @Test
    fun `比较单位 中文取相邻两个字 英文数字取整个词`() {
        assertEquals(setOf("火锅", "锅底", "abc", "42"), grams("火锅底 ABC 42"))
        assertEquals(setOf("雨"), grams("雨！"))
        assertEquals(setOf("abc"), grams("ＡＢＣ"), "全角的字母当成半角的")
        assertEquals(emptySet(), grams("，。！ "))
    }

    @Test
    fun `说到什么 想起和它有关的那几条`() {
        assertEquals(listOf("最喜欢吃火锅，尤其是番茄锅底。"), lore.recall("晚上想吃火锅").map { it.text })
        assertEquals(listOf("住在海边的小城，冬天风很大。"), lore.recall("海边是不是很冷").map { it.text })
        assertTrue(lore.recall("外面在下雨天").any { "听雨声" in it.text })
    }

    @Test
    fun `提到那个人 那个人的那一块优先想起`() {
        val recalled = lore.recall("阿树最近怎么样")
        assertEquals(listOf("我和阿树", "我和阿树"), recalled.map { it.section })
        assertEquals("阿树是小时候的邻居，一起在河边捉过蜻蜓。", recalled[0].text, "按资料库里原来的顺序给")
    }

    @Test
    fun `没关系的话什么都想不起来 满大街的词不算话题`() {
        assertEquals(emptyList(), lore.recall("今天怎么样"))
        assertEquals(emptyList(), lore.recall("你在干嘛"))
        assertEquals(emptyList(), lore.recall("   "))
        assertEquals(emptyList(), lore.recall("量子力学的波函数"))
        assertEquals(emptyList(), Lore().recall("火锅"))
    }

    @Test
    fun `条数和总长度都有上限`() {
        val topic = "火锅 下雨天 薄荷 阿树 蜻蜓 北方 海边"
        assertEquals(6, lore.recall(topic).size)
        assertEquals(2, lore.recall(topic, limit = 2).size)
        val short = lore.recall(topic, maxChars = 30)
        assertTrue(short.isNotEmpty())
        assertTrue(short.sumOf { it.text.length } <= 30)
        assertEquals(emptyList(), lore.recall(topic, maxChars = 3))
    }

    @Test
    fun `想起来的按原来的顺序一条一行`() {
        val recalled = lore.recall("火锅和海边")
        assertEquals("- 最喜欢吃火锅，尤其是番茄锅底。\n- 住在海边的小城，冬天风很大。", renderRecalled(recalled))
        assertEquals(6, lore.size)
    }
}
