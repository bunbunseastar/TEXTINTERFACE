package ati.app

import ati.core.Version
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** 安装包里的版本号，和 core 里的算法对得上。 */
class BuildVersionTest {

    @Test
    fun `安装包的版本名是 主点次点修订`() {
        assertEquals(BuildConfig.VERSION_NAME, Version.parse(BuildConfig.VERSION_NAME).toString())
    }

    @Test
    fun `安装包的数字版本号 是照 core 的算法从版本名算出来的`() {
        assertEquals(Version.parse(BuildConfig.VERSION_NAME).code, BuildConfig.VERSION_CODE)
        assertTrue(BuildConfig.VERSION_CODE > 0)
    }

    @Test
    fun `应用的标识没有被改动`() {
        // 这个标识一改，手机就把它当成另一个应用，原来的数据就接不上了
        assertEquals("io.github.bunbunseastar.ati", BuildConfig.APPLICATION_ID)
    }
}
