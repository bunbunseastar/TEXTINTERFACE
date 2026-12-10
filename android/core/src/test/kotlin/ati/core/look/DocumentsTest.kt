package ati.core.look

import java.io.ByteArrayOutputStream
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertNull
import kotlin.test.assertTrue

/** 认种类、取文字：只用 Java 自带的东西读 Word / PPT / Excel / 电子书。 */
class DocumentsTest {
    private fun zip(vararg files: Pair<String, String>): ByteArray {
        val out = ByteArrayOutputStream()
        ZipOutputStream(out).use { z ->
            for ((name, text) in files) {
                z.putNextEntry(ZipEntry(name))
                z.write(text.toByteArray())
                z.closeEntry()
            }
        }
        return out.toByteArray()
    }

    @Test
    fun `认种类 先看扩展名 再看系统给的类型`() {
        assertEquals(ShownKind.IMAGE, kindOf("a.JPG", null))
        assertEquals(ShownKind.VIDEO, kindOf("a.mp4", "application/octet-stream"))
        assertEquals(ShownKind.DOCUMENT, kindOf("书.epub", null))
        assertEquals(ShownKind.PDF, kindOf("x", "application/pdf"))
        assertEquals(ShownKind.TEXT, kindOf("note", "text/plain"))
        assertEquals(ShownKind.IMAGE, kindOf("IMG_1", "image/heic"))
        assertNull(kindOf("歌.mp3", "audio/mpeg"))
        assertNull(kindOf("老.doc", null))
        assertTrue("听不了" in whyNotShown("歌.mp3", null))
        assertTrue(".docx" in whyNotShown("老.doc", null))
    }

    @Test
    fun `文字 UTF-8 和 GB18030 都读得出 截在半个字上也行`() {
        assertEquals("你好", decodeText("你好".toByteArray(Charsets.UTF_8)))
        assertEquals("你好", decodeText(byteArrayOf(0xEF.toByte(), 0xBB.toByte(), 0xBF.toByte()) + "你好".toByteArray()))
        assertEquals("中文", decodeText("中文".toByteArray(charset("GB18030"))))
        val cut = "你好呀".toByteArray(Charsets.UTF_8).copyOf(8)
        assertEquals("你好", decodeText(cut))
    }

    @Test
    fun `Word 按段落取字 转义符还原`() {
        val xml = """<w:document><w:body><w:p><w:pPr/><w:r><w:t>第一段</w:t></w:r><w:r><w:t xml:space="preserve"> 接着 &amp; 写</w:t></w:r></w:p>""" +
            """<w:p><w:r><w:tab/><w:t>第二段</w:t></w:r></w:p></w:body></w:document>"""
        assertEquals("第一段 接着 & 写\n第二段", documentText("a.docx", zip("word/document.xml" to xml)))
    }

    @Test
    fun `PPT 按页的先后 不按文件名的字母顺序`() {
        val slide = { t: String -> """<p:sld><a:p><a:r><a:t>$t</a:t></a:r></a:p></p:sld>""" }
        val text = documentText("a.pptx", zip("ppt/slides/slide10.xml" to slide("十"), "ppt/slides/slide2.xml" to slide("二")))
        assertEquals("【第 2 页】\n二\n\n【第 10 页】\n十", text)
    }

    @Test
    fun `Excel 共享字符串和数字都取出来 一行一行`() {
        val shared = """<sst><si><t>名字</t></si><si><t>阿澄</t></si></sst>"""
        val sheet = """<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>3</v></c></row>""" +
            """<row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2" t="inlineStr"><is><t>好</t></is></c></row></sheetData></worksheet>"""
        val text = documentText("a.xlsx", zip("xl/sharedStrings.xml" to shared, "xl/worksheets/sheet1.xml" to sheet))
        assertEquals("【第 1 张表】\n名字\t3\n阿澄\t好", text)
    }

    @Test
    fun `电子书 照书脊的顺序读 不要目录页的样式和脚本`() {
        val container = """<container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>"""
        val opf = """<package><manifest><item id="c2" href="ch2.xhtml"/><item id="c1" href="ch1.xhtml"/></manifest>""" +
            """<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>"""
        val ch1 = """<html><head><title>不要</title><style>p{}</style></head><body><h1>第一章</h1><p>开始了</p></body></html>"""
        val ch2 = """<html><body><p>然后<br/>结束</p><script>x()</script></body></html>"""
        val text = documentText(
            "书.epub",
            zip("META-INF/container.xml" to container, "OEBPS/content.opf" to opf, "OEBPS/ch2.xhtml" to ch2, "OEBPS/ch1.xhtml" to ch1),
        )
        assertEquals("第一章\n开始了\n\n然后\n结束", text)
    }

    @Test
    fun `坏了的文件 说打不开 不崩`() {
        assertFailsWith<DocumentError> { documentText("a.docx", "不是 zip".toByteArray()) }
        assertFailsWith<DocumentError> { documentText("a.docx", zip("other.xml" to "<x/>")) }
    }
}
