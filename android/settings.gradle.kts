// 打包用到的组件只从 Google 和 Maven 的官方仓库取。
pluginManagement {
    repositories {
        google()
        mavenCentral()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "Augustine-Android"

// core：纯 Kotlin，不碰安卓，测试在电脑上就能跑。
// app：安卓这一层。
include(":core", ":app")
