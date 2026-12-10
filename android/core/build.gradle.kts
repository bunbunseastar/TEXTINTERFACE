import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("org.jetbrains.kotlin.jvm")
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
        // 打包工具跑在 JDK 21 上，但这里的代码最后要在安卓上运行：
        // 只许用到 JDK 17 为止就有的东西，免得用上安卓没有的新接口。
        freeCompilerArgs.add("-Xjdk-release=17")
    }
}

dependencies {
    testImplementation(kotlin("test"))
    // 只给电脑上的自动测试用：让记忆库的 SQL 在电脑上真的跑一遍。
    // 不进安装包——手机上用的是安卓自带的 SQLite（见 app 里的 AndroidSql）。
    testImplementation("org.xerial:sqlite-jdbc:3.46.1.0")
}

tasks.test {
    // 上面那个库用之前要先解出一个小文件：让它解到打包的中间产物那边，不放系统的临时文件夹
    val native = layout.buildDirectory.dir("sqlite-native").get().asFile
    doFirst { native.mkdirs() }
    systemProperty("org.sqlite.tmpdir", native.path)
}
