package ati.core.body

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

class ShakeTest {
    private val detector = ShakeDetector()
    private var at = 0L

    private fun still(ms: Long = 100): Boolean {
        at += ms
        return detector.feed(0.0, GRAVITY, 0.0, at)
    }

    private fun jolt(ms: Long = 100): Boolean {
        at += ms
        return detector.feed(25.0, 5.0, 3.0, at)
    }

    /** 冲一下再落回去，返回这一下里有没有凑成「摇了一次」。 */
    private fun swing(): Boolean {
        val first = jolt()
        val second = still()
        return first || second
    }

    @Test
    fun `手机放着不动 不算摇`() {
        repeat(200) { assertFalse(still()) }
    }

    @Test
    fun `短时间里冲上去三下 算摇了一次`() {
        assertFalse(swing())
        assertFalse(swing())
        assertTrue(swing())
    }

    @Test
    fun `只有一两下 不算 比如拿起来 放下`() {
        assertFalse(swing())
        assertFalse(swing())
        repeat(30) { assertFalse(still()) }
        // 隔了好久又来一下：前面那两下已经不算了
        assertFalse(swing())
        assertFalse(swing())
    }

    @Test
    fun `一直停在很大的数上 只算一下`() {
        repeat(40) { assertFalse(jolt(20)) }
    }

    @Test
    fun `一直摇着不停 隔一阵才再算一次`() {
        var count = 0
        // 摇 6 秒，每 200 毫秒一个来回
        repeat(30) { if (swing()) count++ }
        assertEquals(3, count)
    }

    @Test
    fun `不听了以后 数到一半的不留着`() {
        assertFalse(swing())
        assertFalse(swing())
        detector.reset()
        assertFalse(swing())
        assertFalse(swing())
        assertTrue(swing())
    }
}
