plugins {
    alias(libs.plugins.android.application)
}

layout.buildDirectory.set(rootProject.layout.buildDirectory.dir("projectivy-grant-client"))

android {
    namespace = "com.naveen.avtest.client"
    compileSdk = 37
    defaultConfig {
        applicationId = "com.naveen.avtest.client"
        minSdk = 26
        targetSdk = 35
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_21
        targetCompatibility = JavaVersion.VERSION_21
    }
    flavorDimensions += "caller"
    productFlavors {
        create("allowed") { dimension = "caller"; applicationIdSuffix = ".allowed" }
        create("other") { dimension = "caller"; applicationIdSuffix = ".other" }
    }
}

androidComponents.beforeVariants(androidComponents.selector().withBuildType("release")) { it.enable = false }

dependencies {
    implementation(project(":projectivyapi"))
}
