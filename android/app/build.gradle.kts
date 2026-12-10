import java.util.Properties
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val atiVersion: String = providers.gradleProperty("ati.version").get()

// 和 core 里 Version.code 同一个算法；app 的测试会核对两边算出来的一样。
fun versionCodeOf(text: String): Int {
    val parts = text.split(".").map { it.toInt() }
    require(parts.size == 3) { "版本号要写成 主.次.修订，现在是：$text" }
    return parts[0] * 10000 + parts[1] * 100 + parts[2]
}

// 正式版用哪把钥匙签名：写在 local.properties（只属于这台电脑、不进 Git）里，钥匙文件本身也不进 Git：
//     ati.signing.storeFile=D\:/dev/keys/ati-signing.keystore
//     ati.signing.storePassword=…
//     ati.signing.keyAlias=…
//     ati.signing.keyPassword=…
// 用户 2026-12-09 定的：沿用以前给调试版签名的那把钥匙（这样手机上能直接盖着装，数据不丢），复制一份放在 D:\dev\keys。
// 钥匙丢了，以后的版本就不能盖着装了：要备份 → 卸载 → 装新的 → 恢复。
val localProperties = Properties().apply {
    val file = rootProject.file("local.properties")
    if (file.isFile) file.inputStream().use { load(it) }
}
fun signing(name: String): String? = localProperties.getProperty("ati.signing.$name")?.trim()?.takeIf { it.isNotEmpty() }
val signingReady = listOf("storeFile", "storePassword", "keyAlias", "keyPassword").all { signing(it) != null }

android {
    namespace = "ati.app"
    compileSdk = 36

    defaultConfig {
        applicationId = "io.github.bunbunseastar.ati"
        minSdk = 26
        targetSdk = 36
        versionCode = versionCodeOf(atiVersion)
        versionName = atiVersion
    }

    buildFeatures {
        buildConfig = true
    }

    signingConfigs {
        if (signingReady) {
            create("release") {
                storeFile = file(signing("storeFile")!!)
                storePassword = signing("storePassword")
                keyAlias = signing("keyAlias")
                keyPassword = signing("keyPassword")
            }
        }
    }

    buildTypes {
        // 正式版：不能被电脑接上数据线调试（读不到她的数据），也没有「连开发电脑上的假服务」那个口子。
        // 不压缩、不混淆代码（出了问题日志里的名字看得懂；安装包本来就小）。
        getByName("release") {
            isMinifyEnabled = false
            if (signingReady) signingConfig = signingConfigs.getByName("release")
        }
    }

    // 使用说明和已知问题：原文在 docs/guide，打包进安装包，「关于」页里能看
    sourceSets.getByName("main").assets.srcDir(rootProject.file("docs/guide"))

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

dependencies {
    implementation(project(":core"))
    testImplementation(kotlin("test"))
}

// 打出正式版的安装包，并放一份到工程的 dist 文件夹里，名字带版本号；使用说明也放一份在旁边。
// 调试版（虚拟手机上连假服务用）照旧用 assembleDebug 打，不放进 dist。
tasks.register<Copy>("apk") {
    dependsOn("assembleRelease")
    doFirst {
        check(signingReady) { "local.properties 里没有写签名用的钥匙（ati.signing.*），打不了正式版。见 app/build.gradle.kts 开头。" }
    }
    from(layout.buildDirectory.file("outputs/apk/release/app-release.apk")) {
        rename { "ATI-$atiVersion.apk" }
    }
    from(rootProject.file("docs/guide/USER_GUIDE.md")) {
        rename { "ATI-使用说明.md" }
    }
    into(rootProject.layout.projectDirectory.dir("dist"))
}
