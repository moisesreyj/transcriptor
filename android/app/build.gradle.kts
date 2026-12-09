plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "app.transcriptor.grabadora"
    compileSdk = 34

    defaultConfig {
        applicationId = "app.transcriptor.grabadora"
        minSdk = 26
        targetSdk = 34
        versionCode = 11
        versionName = "0.10.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

// Sin dependencias extra: solo el SDK de Android (Storage Access Framework) y la librería estándar de Kotlin.
