// ignore_for_file: deprecated_member_use

import 'dart:html' as html;

import 'platform_adapter.dart';

class WebPlatformAdapter implements PlatformAdapter {
  @override
  String? getLocalStorage(String key) {
    try {
      return html.window.localStorage[key];
    } catch (_) {
      return null;
    }
  }

  @override
  void setLocalStorage(String key, String value) {
    try {
      html.window.localStorage[key] = value;
    } catch (_) {}
  }

  @override
  Future<void> clearLocalStorage() async {
    try {
      // 清除设置相关的 localStorage key，保留登录 token 等关键数据
      const keysToRemove = [
        'app_language',
        'app_theme_mode',
      ];
      for (final key in keysToRemove) {
        html.window.localStorage.remove(key);
      }
    } catch (_) {}

    // Account-scoped E2EE vaults are intentionally retained on logout so a
    // later login can recover encrypted history. They are isolated by the
    // authenticated account and never claim the legacy global database.
  }

  @override
  String? getBrowserLanguage() {
    try {
      return html.window.navigator.language;
    } catch (_) {
      return null;
    }
  }
}

PlatformAdapter getAdapterInstance() => WebPlatformAdapter();
