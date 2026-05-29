package com.tgstream.app

import android.app.Application
import com.tgstream.app.data.Repository
import com.tgstream.app.data.SettingsStore

class TgStreamApp : Application() {
    lateinit var settings: SettingsStore
        private set
    lateinit var repository: Repository
        private set

    override fun onCreate() {
        super.onCreate()
        settings = SettingsStore.get(this)
        repository = Repository(settings)
    }
}
