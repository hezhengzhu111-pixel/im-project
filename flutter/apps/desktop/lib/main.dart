import 'dart:async';
import 'dart:convert';

import 'package:crypto/crypto.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:im_core/core.dart';
import 'package:im_rust_bridge/im_rust_bridge.dart';
import 'package:im_shared_features/chat.dart' as chat;
import 'package:im_shared_features/auth.dart';
import 'package:im_shared_features/e2ee.dart';
import 'package:windows_single_instance/windows_single_instance.dart';
import 'app.dart';
import 'adapters/desktop_network_adapter.dart';
import 'adapters/desktop_storage_adapter.dart';
import 'adapters/desktop_file_picker_adapter.dart';
import 'adapters/desktop_notification_adapter.dart';
import 'adapters/desktop_clipboard_adapter.dart';
import 'adapters/desktop_share_adapter.dart';
import 'adapters/desktop_audio_recorder_adapter.dart';
import 'adapters/desktop_ws_adapter.dart';
import 'adapters/services/noop_analytics_adapter.dart';
import 'adapters/services/noop_error_reporter_adapter.dart';
import 'adapters/services/noop_push_adapter.dart';
import 'core/di/platform_providers.dart';
import 'core/config/desktop_endpoint_config.dart';
import 'core/config/desktop_windows_config.dart';
import 'core/activation/desktop_activation_controller.dart';
import 'core/logging/app_logger.dart';
import 'core/settings/settings_persistence.dart';
import 'core/startup/fatal_startup_app.dart';
import 'core/startup/desktop_rust_bridge_startup.dart';
import 'core/startup/desktop_readiness_probe.dart';
import 'core/startup/desktop_startup_diagnostics.dart';
import 'core/window/desktop_window_lifecycle.dart';
import 'adapters/e2ee/desktop_key_store.dart';
import 'adapters/e2ee/desktop_session_store.dart';
import 'features/chat/data/desktop_persistent_outbox.dart';
import 'features/chat/data/desktop_sent_message_cache.dart';

void main(List<String> arguments) async {
  WidgetsFlutterBinding.ensureInitialized();
  await bootstrapDesktop(arguments);
}

Future<void> bootstrapDesktop(List<String> arguments) async {
  const appEnvironment = String.fromEnvironment(
    'APP_ENV',
    defaultValue: 'development',
  );
  const apiBase = String.fromEnvironment('API_BASE_URL');
  const wsBase = String.fromEnvironment('WS_BASE_URL');
  const endpointId = String.fromEnvironment('ENDPOINT_ID');
  const buildVersion = String.fromEnvironment('BUILD_VERSION');
  const buildCommit = String.fromEnvironment('BUILD_COMMIT');
  const releaseBuild = bool.fromEnvironment('dart.vm.product');
  final diagnostics = DesktopStartupDiagnostics(
    environment: appEnvironment,
    endpointId: endpointId,
    buildVersion: buildVersion,
    buildCommit: buildCommit,
    bridgeApiVersion: DesktopRustBridgeStartup.expectedApiVersion,
  );
  void showFatal({
    required String title,
    required String message,
    required String failureCode,
    bool retryable = false,
  }) {
    runApp(FatalStartupApp(
      title: title,
      message: message,
      onRetry: retryable ? () => bootstrapDesktop(arguments) : null,
      onExportDiagnostics: () => diagnostics.export(
        failureCode: failureCode,
      ),
    ));
  }
  const endpointConfig = DesktopEndpointConfig(
    environment: appEnvironment,
    apiBaseUrl: apiBase,
    wsBaseUrl: wsBase,
    endpointId: endpointId,
    releaseBuild: releaseBuild,
  );
  final endpointError = endpointConfig.validate();
  if (endpointError != null) {
    showFatal(
      title: '客户端配置无效',
      message: endpointError,
      failureCode: 'endpoint_config_invalid',
    );
    return;
  }

  final windowsConfig = DesktopWindowsConfig.fromEnvironment(
    releaseBuild: releaseBuild,
  );
  final windowsConfigError = windowsConfig.validate();
  if (windowsConfigError != null) {
    showFatal(
      title: 'Windows 客户端配置无效',
      message: windowsConfigError,
      failureCode: 'windows_config_invalid',
    );
    return;
  }
  // Initialize logging before fallible local persistence and native services so
  // every subsequent startup failure has a sanitized diagnostic record.
  await AppLogger.init(
    errorReporter: NoopErrorReporterAdapter(),
  );

  late final SettingsPersistence settingsPersistence;
  late final String savedLanguage;
  late final ThemeMode savedThemeMode;
  try {
    settingsPersistence = SettingsPersistence();
    await settingsPersistence.init();
    savedLanguage = settingsPersistence.getLanguage();
    savedThemeMode = settingsPersistence.getThemeMode();
  } catch (error, stackTrace) {
    AppLogger().error(
      'Desktop settings initialization failed',
      error,
      stackTrace,
      'storage',
    );
    showFatal(
      title: '本地设置初始化失败',
      message: '无法读取本地设置。请重试；若问题仍然存在，请使用安装包修复功能。',
      failureCode: 'desktop_settings_init_failed',
      retryable: true,
    );
    return;
  }

  late final DesktopStorageService storageService;
  try {
    storageService = await DesktopStorageService.create();
  } catch (error, stackTrace) {
    AppLogger().error(
      'Desktop local storage initialization failed',
      error,
      stackTrace,
      'storage',
    );
    showFatal(
      title: '本地存储初始化失败',
      message: '无法打开本地存储。请重试；若问题仍然存在，请使用安装包修复功能。',
      failureCode: 'desktop_storage_init_failed',
      retryable: true,
    );
    return;
  }

  final rustGateway = FrbRustGateway();

  // Initialize Rust bridge. A failure here is fatal: the E2EE and low-level
  // networking code cannot function without it. Show a minimal error app
  // instead of silently continuing with a broken provider tree.
  try {
    await DesktopRustBridgeStartup(
      initialize: rustGateway.init,
      selfTest: rustGateway.generateKeyBundleJson,
    ).verify();
  } catch (e, st) {
    AppLogger().error('Rust bridge initialization failed', e, st, 'rust');
    showFatal(
      title: '客户端启动失败',
      message:
          'Rust Bridge 初始化失败。请检查安装包是否完整，或重新安装本客户端。',
      failureCode: 'rust_bridge_init_failed',
      retryable: true,
    );
    return;
  }

  final windowLifecycle = DesktopWindowLifecycleController(
    appName: windowsConfig.appName,
    policy: windowsConfig.windowPolicy!,
    onError: (code, error, stackTrace) {
      AppLogger().error(code, error, stackTrace, 'window');
    },
  );
  try {
    await windowLifecycle.initialize();
  } catch (error, stackTrace) {
    AppLogger().error(
      'Windows window/tray initialization failed',
      error,
      stackTrace,
      'window',
    );
    try {
      await windowLifecycle.dispose();
    } catch (_) {
      // The original initialization failure remains the actionable cause.
    }
    showFatal(
      title: 'Windows 窗口组件初始化失败',
      message: '窗口或系统托盘组件启动失败。请使用安装包修复功能，或重新安装客户端。',
      failureCode: 'windows_window_init_failed',
      retryable: true,
    );
    return;
  }
  final activationController = DesktopActivationController(
    uriScheme: windowsConfig.uriScheme,
    onWindowActivate: windowLifecycle.showAndFocus,
  );
  activationController.handleArguments(arguments);

  final secureStorageService = DesktopSecureStorageAdapter();
  final networkService = DesktopNetworkService(
    baseUrl: apiBase,
    secureStorage: secureStorageService,
  );
  final notificationAdapter = DesktopNotificationAdapter(
    config: windowsConfig,
    onPayload: activationController.handleNotificationPayload,
  );
  try {
    await notificationAdapter.initialize();
  } catch (error, stackTrace) {
    AppLogger().error(
      'Windows notification initialization failed',
      error,
      stackTrace,
      'notification',
    );
    if (releaseBuild) {
      await activationController.dispose();
      await windowLifecycle.dispose();
      showFatal(
        title: 'Windows 通知初始化失败',
        message: '通知组件注册失败。请使用安装包修复功能，或重新安装客户端。',
        failureCode: 'windows_notification_init_failed',
        retryable: true,
      );
      return;
    }
  }
  if (windowsConfig.notificationsConfigured) {
    try {
      await WindowsSingleInstance.ensureSingleInstance(
        arguments,
        windowsConfig.singleInstanceId,
        onSecondWindow: activationController.handleArguments,
      );
    } catch (error, stackTrace) {
      AppLogger().error(
        'Windows single-instance registration failed',
        error,
        stackTrace,
        'activation',
      );
      await activationController.dispose();
      await windowLifecycle.dispose();
      showFatal(
        title: 'Windows 单实例注册失败',
        message: '无法注册客户端唤起通道。请关闭其他客户端进程后重试，或使用安装包修复功能。',
        failureCode: 'windows_single_instance_init_failed',
        retryable: true,
      );
      return;
    }
  }

  runApp(ProviderScope(
    overrides: [
      // 平台能力适配器
      filePickerPortProvider.overrideWithValue(DesktopFilePickerAdapter()),
      notificationPortProvider.overrideWithValue(notificationAdapter),
      clipboardPortProvider.overrideWithValue(DesktopClipboardAdapter()),
      sharePortProvider.overrideWithValue(DesktopShareAdapter()),
      audioRecorderPortProvider
          .overrideWithValue(DesktopAudioRecorderAdapter()),
      // 网络和存储适配器
      httpClientProvider.overrideWithValue(networkService),
      storageProvider.overrideWithValue(storageService),
      secureStorageProvider.overrideWithValue(secureStorageService),
      wsClientProvider.overrideWithValue(
        DesktopWsAdapter(
          ticketUrl: AuthEndpoints.wsTicket,
          wsBaseUrl: '$wsBase${WsEndpoints.path}',
          ticketProvider: () async {
            final response = await networkService.post<Map<String, dynamic>>(
              AuthEndpoints.wsTicket,
              fromJson: (json) => json,
            );
            return response.data['ticket'] as String?;
          },
        ),
      ),
      // E2EE 适配器
      e2eeAdapterProvider.overrideWithValue(rustGateway),
      e2eeKeyStoreProvider.overrideWith((ref) {
        final accountId = ref.watch(currentUserIdProvider);
        if (accountId == null || accountId.isEmpty) {
          throw StateError('E2EE key vault requires an authenticated account');
        }
        return DesktopKeyStore(
          accountId: accountId,
          storage: ref.watch(secureStorageProvider),
        );
      }),
      e2eeSessionStoreProvider.overrideWith((ref) {
        final accountId = ref.watch(currentUserIdProvider);
        if (accountId == null || accountId.isEmpty) {
          throw StateError(
            'E2EE session vault requires an authenticated account',
          );
        }
        return DesktopSessionStore(
          accountId: accountId,
          storage: ref.watch(secureStorageProvider),
        );
      }),
      e2eeMetaStoreProvider.overrideWith((ref) {
        final accountId = ref.watch(currentUserIdProvider);
        if (accountId == null || accountId.isEmpty) {
          throw StateError('E2EE metadata requires an authenticated account');
        }
        return E2eeMetaStore(
          ref.watch(secureStorageProvider),
          namespace: sha256.convert(utf8.encode(accountId)).toString(),
        );
      }),
      // 聊天状态：显式注入 Desktop E2EE 依赖，确保 Desktop 端 E2EE 真正可用。
      chat.chatStateProvider.overrideWith((ref) {
        final accountId = ref.watch(currentUserIdProvider);
        final wsClient = ref.watch(wsClientProvider);
        final outbox = accountId == null || accountId.isEmpty
            ? null
            : DesktopPersistentOutbox(
                accountId: accountId,
                secureStorage: ref.watch(secureStorageProvider),
                isOnline: () => wsClient.isConnected,
              );
        final sentMessageCache = accountId == null || accountId.isEmpty
            ? null
            : DesktopSentMessageCache(
                accountId: accountId,
                secureStorage: ref.watch(secureStorageProvider),
              );
        if (outbox != null) {
          ref.onDispose(() => unawaited(outbox.dispose()));
        }
        if (sentMessageCache != null) {
          ref.onDispose(() => unawaited(sentMessageCache.dispose()));
        }
        return chat.ChatNotifier(
          ref.watch(chat.messageApiProvider),
          chat.MessagePipeline(),
          wsClient,
          () => ref.read(currentUserIdProvider),
          e2eeManager: ref.watch(e2eeManagerProvider),
          e2eeMetaStore: ref.watch(e2eeMetaStoreProvider),
          sentMessageCache: sentMessageCache,
          outbox: outbox,
        );
      }),
      // 第三方服务适配器
      analyticsProvider.overrideWithValue(NoopAnalyticsAdapter()),
      errorReporterProvider.overrideWithValue(NoopErrorReporterAdapter()),
      pushProvider.overrideWithValue(NoopPushAdapter()),
      // 设置持久化（从本地存储恢复）
      languageProvider.overrideWith((ref) => savedLanguage),
      themeModeProvider.overrideWith((ref) => savedThemeMode),
    ],
    child: App(
      settingsPersistence: settingsPersistence,
      appTitle: windowsConfig.appName,
      activationController: activationController,
      windowLifecycle: windowLifecycle,
    ),
  ));
  WidgetsBinding.instance.addPostFrameCallback((_) {
    unawaited(
      DesktopReadinessProbe.publish(
        environment: appEnvironment,
        endpointId: endpointId,
        bridgeApiVersion: DesktopRustBridgeStartup.expectedApiVersion,
      ).catchError((Object error, StackTrace stackTrace) {
        AppLogger().error(
          'Desktop readiness probe failed',
          error,
          stackTrace,
          'startup',
        );
      }),
    );
  });
}
