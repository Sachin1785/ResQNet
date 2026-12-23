pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositories {
        google()
        mavenCentral()
    }
}
rootProject.name = "resqnet-sos-mesh"

include(":mesh-core")

// The Android app needs the Android SDK (local.properties sdk.dir or ANDROID_HOME).
// mesh-core (all protocol logic) builds and tests on any JDK 17+ without it.
val hasAndroidSdk = file("local.properties").let { it.exists() && it.readText().contains("sdk.dir") } ||
    !System.getenv("ANDROID_HOME").isNullOrBlank() || !System.getenv("ANDROID_SDK_ROOT").isNullOrBlank()
if (hasAndroidSdk) include(":app")
