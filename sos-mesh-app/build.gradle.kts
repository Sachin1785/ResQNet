// Versions are kept mutually compatible: Gradle 8.11.1 (wrapper), AGP 8.7.3, Kotlin 2.0.21,
// KSP 2.0.21-1.0.28, Compose compiler = Kotlin plugin 2.0.21. Run Gradle with JDK 17 or 21.
plugins {
    kotlin("jvm") version "2.0.21" apply false
    id("com.android.application") version "8.7.3" apply false
    kotlin("android") version "2.0.21" apply false
    id("org.jetbrains.kotlin.plugin.compose") version "2.0.21" apply false
    id("com.google.devtools.ksp") version "2.0.21-1.0.28" apply false
}
