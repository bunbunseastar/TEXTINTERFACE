package ati.core.body

import kotlin.math.sqrt

/*
 * 认「用户摇了摇手机」。只在她睡着、屏幕亮着的时候才听手机的加速度（不需要任何权限），用来把她弄醒。
 *
 * 做法：手机不动时加速度的大小就是重力（约 9.8）。用力摇的时候会一下一下地冲到两倍多；
 * 短时间里冲上去好几下才算「摇了一次」——走路、放下手机、拿起手机都只有一两下，不算。
 * 这里只管认，认出来以后算不算弄醒她、要几次才醒，在 emotion/Slumber.kt 里。
 */

/** 重力加速度（米每二次方秒） */
const val GRAVITY = 9.80665

class ShakeDetector(
    /** 加速度的大小到重力的多少倍才算「冲了一下」 */
    private val strength: Double = 2.2,
    /** 多少毫秒之内冲上去几下，算摇了一次 */
    private val windowMs: Long = 1500,
    private val needed: Int = 3,
    /** 算了一次以后，隔这么久才再算下一次（一直摇着不停，也不会一秒算好几次） */
    private val quietMs: Long = 2500,
) {
    private val peaks = ArrayDeque<Long>()
    private var above = false
    private var lastShakeAt: Long? = null

    /** 喂一个加速度读数（三个方向，米每二次方秒）和它的时间（毫秒）。这一下凑成了「摇了一次」就返回 true。 */
    fun feed(x: Double, y: Double, z: Double, atMs: Long): Boolean {
        val strong = sqrt(x * x + y * y + z * z) >= strength * GRAVITY
        // 只数「从不够到够」的那一下：一直停在很大的数上不算好几下
        if (strong && !above) peaks.addLast(atMs)
        above = strong
        while (peaks.isNotEmpty() && atMs - peaks.first() > windowMs) peaks.removeFirst()
        if (peaks.size < needed) return false
        val last = lastShakeAt
        if (last != null && atMs - last < quietMs) return false
        peaks.clear()
        lastShakeAt = atMs
        return true
    }

    /** 不听了（她醒了、屏幕关了）：之前数到一半的不留着。 */
    fun reset() {
        peaks.clear()
        above = false
        lastShakeAt = null
    }
}
