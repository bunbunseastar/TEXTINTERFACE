import java.util.Properties

plugins {
    id("com.android.application") version "8.13.0" apply false
    id("org.jetbrains.kotlin.android") version "2.2.20" apply false
    id("org.jetbrains.kotlin.jvm") version "2.2.20" apply false
}

// 工程放在名字带中文的文件夹里时，跑测试的进程会找不到编出来的类。
// 所以打包的中间产物可以挪到别处：在 local.properties（只属于这台电脑、不进 Git）里写一行
//     ati.buildRoot=/path/to/ati-build
// 不写就照常放在各模块自己的 build 文件夹里。
val localProperties = Properties().apply {
    val file = rootProject.file("local.properties")
    if (file.isFile) file.inputStream().use { load(it) }
}
val buildRoot: String? = localProperties.getProperty("ati.buildRoot")?.trim()?.takeIf { it.isNotEmpty() }
if (buildRoot != null) {
    allprojects {
        layout.buildDirectory.set(File(buildRoot, project.name))
    }
}
