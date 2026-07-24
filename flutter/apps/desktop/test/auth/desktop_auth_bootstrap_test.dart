import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:im_core/core.dart';
import 'package:im_core_flutter/im_core_flutter.dart';
import 'package:im_desktop/app.dart';
import 'package:im_desktop/core/router/app_router.dart';
import 'package:im_desktop/core/settings/settings_persistence.dart';
import 'package:im_shared_features/auth.dart';
import 'package:im_shared_features/chat.dart' as shared_chat;
import 'package:im_shared_features/contacts.dart' as shared_contacts;
import 'package:shared_preferences/shared_preferences.dart';

class _DeferredAuthRepository implements AuthRepository {
  final restoreCompleter = Completer<AuthResult>();
  int restoreCalls = 0;

  @override
  Future<UserAuthResponse> login(LoginRequest request) async =>
      const UserAuthResponse(success: false);

  @override
  Future<void> logout() async {}

  @override
  Future<UserAuthResponse> register(RegisterRequest request) async =>
      const UserAuthResponse(success: false);

  @override
  Future<AuthResult> restoreSession() {
    restoreCalls++;
    return restoreCompleter.future;
  }
}

class _FakeHttpClient implements HttpClientPort {
  @override
  String get baseUrl => 'https://im.test';

  @override
  Future<ApiResponse<T>> delete<T>(
    String path, {
    dynamic body,
    Map<String, dynamic>? queryParameters,
    required T Function(Map<String, dynamic>) fromJson,
  }) async =>
      ApiResponse<T>(code: 200, message: 'ok', data: fromJson({}));

  @override
  Future<ApiResponse<T>> get<T>(
    String path, {
    Map<String, dynamic>? queryParameters,
    required T Function(Map<String, dynamic>) fromJson,
  }) async =>
      ApiResponse<T>(
        code: 200,
        message: 'ok',
        data: fromJson({'items': <dynamic>[]}),
      );

  @override
  Future<ApiResponse<T>> post<T>(
    String path, {
    dynamic body,
    required T Function(Map<String, dynamic>) fromJson,
  }) async =>
      ApiResponse<T>(
        code: 200,
        message: 'ok',
        data: fromJson(
          path == AuthEndpoints.wsTicket ? {'ticket': 'test-ticket'} : {},
        ),
      );

  @override
  Future<ApiResponse<T>> put<T>(
    String path, {
    dynamic body,
    required T Function(Map<String, dynamic>) fromJson,
  }) async =>
      ApiResponse<T>(code: 200, message: 'ok', data: fromJson({}));

  @override
  void setAuthToken(String? token) {}
}

class _FakeWsClient implements WsClientPort {
  int connectCalls = 0;

  @override
  Stream<WsConnectionState> get connectionState => const Stream.empty();

  @override
  Stream<WsEvent> get events => const Stream.empty();

  @override
  bool get isConnected => connectCalls > 0;

  @override
  String get wsBaseUrl => 'wss://im.test/ws';

  @override
  Future<void> connect(String url) async {
    connectCalls++;
  }

  @override
  Future<void> disconnect() async {}

  @override
  void dispose() {}

  @override
  Future<void> reconnect() async {}

  @override
  void send(Map<String, dynamic> message) {}
}

class _FakeAnalytics implements AnalyticsPort {
  @override
  void setUserId(String? userId) {}

  @override
  void setUserProperties(Map<String, dynamic> properties) {}

  @override
  void trackEvent(String eventName, [Map<String, dynamic>? properties]) {}
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('restores a saved session before showing authenticated content',
      (tester) async {
    SharedPreferences.setMockInitialValues({});
    final settings = SettingsPersistence();
    await settings.init();

    final repository = _DeferredAuthRepository();
    final httpClient = _FakeHttpClient();
    final wsClient = _FakeWsClient();
    final notifier = AuthNotifier(
      repository,
      wsClient,
      httpClient,
      _FakeAnalytics(),
    );
    final router = GoRouter(
      initialLocation: '/',
      routes: [
        GoRoute(
          path: '/',
          builder: (_, __) => const Scaffold(
            body: Text('authenticated-content'),
          ),
        ),
      ],
    );

    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          authStateProvider.overrideWith((ref) => notifier),
          httpClientProvider.overrideWithValue(httpClient),
          wsClientProvider.overrideWithValue(wsClient),
          routerProvider.overrideWithValue(router),
          languageProvider.overrideWith((ref) => 'en'),
          themeModeProvider.overrideWith((ref) => ThemeMode.light),
          shared_chat.chatStateProvider.overrideWith(
            (ref) => shared_chat.ChatNotifier(
              shared_chat.MessageApi(httpClient),
              shared_chat.MessagePipeline(),
              wsClient,
              () => notifier.state.user?.id,
            ),
          ),
          shared_contacts.contactsStateProvider.overrideWith(
            (ref) => shared_contacts.ContactsNotifier(
              shared_contacts.ContactsApi(httpClient),
              wsClient,
            ),
          ),
        ],
        child: App(
          settingsPersistence: settings,
          appTitle: 'Test Messenger',
        ),
      ),
    );
    await tester.pump();

    expect(repository.restoreCalls, 1);
    expect(find.byKey(const ValueKey('auth-bootstrap-splash')), findsOneWidget);
    expect(find.text('authenticated-content'), findsNothing);

    repository.restoreCompleter.complete(
      const AuthSuccess(
        user: User(id: 'u1', username: 'alice'),
        permissions: [],
      ),
    );
    await tester.pumpAndSettle();

    expect(notifier.state.isAuthenticated, isTrue);
    expect(wsClient.connectCalls, 1);
    expect(find.byKey(const ValueKey('auth-bootstrap-splash')), findsNothing);
    expect(find.text('authenticated-content'), findsOneWidget);

    router.dispose();
  });
}
