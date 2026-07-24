import 'dart:async';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:im_core/core.dart';

const _clientTraceId = String.fromEnvironment('CLIENT_TRACE_ID');

/// Desktop HTTP client adapter using Dio with token-based auth.
///
/// Unlike the web adapter which uses cookies, the desktop adapter stores
/// and sends auth tokens via the Authorization header.
class DesktopNetworkService implements HttpClientPort {
  DesktopNetworkService({
    required String baseUrl,
    SecureStoragePort? secureStorage,
    HttpClientAdapter? adapter,
    void Function()? onAuthFailure,
  })
      : _baseUrl = baseUrl,
        _dio = Dio(BaseOptions(
          baseUrl: baseUrl,
          connectTimeout: const Duration(seconds: 30),
          receiveTimeout: const Duration(seconds: 30),
          sendTimeout: const Duration(seconds: 30),
          headers: _clientTraceId.isEmpty
              ? null
              : const {'x-trace-id': _clientTraceId},
        )) {
    if (adapter != null) {
      _dio.httpClientAdapter = adapter;
    }
    _authInterceptor = _AuthInterceptor(
      _dio,
      secureStorage,
      onAuthFailure: onAuthFailure,
    );
    _dio.interceptors.addAll([
      _authInterceptor,
    ]);
  }

  final Dio _dio;
  final String _baseUrl;
  late final _AuthInterceptor _authInterceptor;

  void Function()? get onAuthFailure => _authInterceptor.onAuthFailure;

  set onAuthFailure(void Function()? callback) {
    _authInterceptor.onAuthFailure = callback;
  }

  @override
  String get baseUrl => _baseUrl;

  /// Update the auth token used for subsequent requests.
  @override
  void setAuthToken(String? token) => _authInterceptor.setAuthToken(token);

  @override
  Future<ApiResponse<T>> get<T>(
    String path, {
    Map<String, dynamic>? queryParameters,
    required T Function(Map<String, dynamic>) fromJson,
  }) async {
    final response = await _dio.get<Map<String, dynamic>>(
      path,
      queryParameters: queryParameters,
    );
    return _parseResponse(response, fromJson);
  }

  @override
  Future<ApiResponse<T>> post<T>(
    String path, {
    dynamic body,
    required T Function(Map<String, dynamic>) fromJson,
  }) async {
    final data = _prepareBody(body);
    final response = await _dio.post<Map<String, dynamic>>(path, data: data);
    return _parseResponse(response, fromJson);
  }

  @override
  Future<ApiResponse<T>> put<T>(
    String path, {
    dynamic body,
    required T Function(Map<String, dynamic>) fromJson,
  }) async {
    final response = await _dio.put<Map<String, dynamic>>(path, data: body);
    return _parseResponse(response, fromJson);
  }

  @override
  Future<ApiResponse<T>> delete<T>(
    String path, {
    dynamic body,
    Map<String, dynamic>? queryParameters,
    required T Function(Map<String, dynamic>) fromJson,
  }) async {
    final response = await _dio.delete<Map<String, dynamic>>(
      path,
      data: body,
      queryParameters: queryParameters,
    );
    return _parseResponse(response, fromJson);
  }

  /// Converts body to FormData if it contains binary data (Uint8List).
  /// Dio on native platforms does not auto-detect binary in Maps.
  /// Ensures MultipartFile has a filename (required by the backend).
  dynamic _prepareBody(dynamic body) {
    if (body is Map<String, dynamic>) {
      final hasBinary = body.values.any((v) => v is Uint8List);
      if (hasBinary) {
        final map = <String, dynamic>{};
        for (final entry in body.entries) {
          if (entry.value is Uint8List) {
            final fileName = body['fileName'] as String? ?? 'file';
            map[entry.key] = MultipartFile.fromBytes(
              entry.value as Uint8List,
              filename: fileName,
            );
          } else if (entry.key != 'fileName') {
            // fileName is embedded in MultipartFile, skip as separate field
            map[entry.key] = entry.value;
          }
        }
        return FormData.fromMap(map);
      }
    }
    return body;
  }

  ApiResponse<T> _parseResponse<T>(
    Response<Map<String, dynamic>> response,
    T Function(Map<String, dynamic>) fromJson,
  ) {
    final data = response.data;
    if (data == null) {
      return ApiResponse<T>(
        code: response.statusCode ?? 0,
        message: 'Empty response',
        data: null as T,
      );
    }

    final code = data['code'] as int? ?? 0;
    final message = data['message'] as String? ?? '';
    final success = data['success'] as bool?;

    if (success == false || (code != 0 && code != 200)) {
      throw DioException(
        requestOptions: response.requestOptions,
        response: response,
        type: DioExceptionType.badResponse,
        message:
            message.isNotEmpty ? message : 'Request failed with code $code',
      );
    }

    final rawData = data['data'];
    dynamic parsedData;
    if (rawData is Map<String, dynamic>) {
      parsedData = fromJson(rawData);
    } else if (rawData is List) {
      parsedData = fromJson({'items': rawData});
    } else if (rawData == null) {
      parsedData = null;
    } else {
      parsedData = rawData;
    }
    return ApiResponse<T>(
      code: code,
      message: message,
      data: parsedData as T,
      timestamp: data['timestamp'] as int?,
    );
  }
}

class _AuthInterceptor extends Interceptor {
  _AuthInterceptor(
    this._dio,
    this._secureStorage, {
    this.onAuthFailure,
  }) {
    _loadTokenFromStorage();
  }
  final Dio _dio;
  final SecureStoragePort? _secureStorage;
  bool _isRefreshing = false;
  final List<Completer<void>> _refreshQueue = [];
  String? _authToken;
  void Function()? onAuthFailure;

  /// Pre-load token from secure storage into memory cache.
  Future<void> _loadTokenFromStorage() async {
    try {
      final secureStorage = _secureStorage;
      if (secureStorage != null) {
        _authToken = await secureStorage.read('access_token');
      }
    } catch (_) {}
  }

  /// Update the stored auth token. Call after login/refresh.
  void setAuthToken(String? token) {
    _authToken = token;
  }

  @override
  void onRequest(
    RequestOptions options,
    RequestInterceptorHandler handler,
  ) async {
    if (options.path == AuthEndpoints.refresh) {
      final refreshToken = await _secureStorage?.read('refresh_token');
      if (refreshToken != null && refreshToken.isNotEmpty) {
        options.headers['Authorization'] = 'Bearer $refreshToken';
      }
    } else if (_authToken case final authToken?
        when authToken.isNotEmpty) {
      options.headers['Authorization'] = 'Bearer $authToken';
    } else {
      await _loadTokenFromStorage();
      if (_authToken case final authToken? when authToken.isNotEmpty) {
        options.headers['Authorization'] = 'Bearer $authToken';
      }
    }
    if (options.path == UserEndpoints.logout) {
      final refreshToken = await _secureStorage?.read('refresh_token');
      if (refreshToken != null && refreshToken.isNotEmpty) {
        options.headers['x-refresh-token'] = refreshToken;
      }
    }
    handler.next(options);
  }

  @override
  void onResponse(
    Response<dynamic> response,
    ResponseInterceptorHandler handler,
  ) async {
    if (response.requestOptions.path == AuthEndpoints.refresh) {
      await _storeTokenResponse(response.data);
    }
    handler.next(response);
  }

  @override
  void onError(DioException err, ErrorInterceptorHandler handler) async {
    if (err.response?.statusCode == 401) {
      if (_shouldSkipRefresh(err.requestOptions.path)) {
        handler.next(err);
        return;
      }

      if (_isRefreshing) {
        final completer = Completer<void>();
        _refreshQueue.add(completer);
        try {
          await completer.future;
        } catch (_) {
          handler.next(err);
          return;
        }

        try {
          if (_authToken != null) {
            err.requestOptions.headers['Authorization'] =
                'Bearer $_authToken';
          }
          final retryResponse = await _dio.fetch(err.requestOptions);
          handler.resolve(retryResponse);
          return;
        } catch (e) {
          handler.next(err);
          return;
        }
      }

      _isRefreshing = true;
      try {
        await _dio.post<Map<String, dynamic>>(
          AuthEndpoints.refresh,
          data: const <String, dynamic>{},
        );

        for (final completer in _refreshQueue) {
          completer.complete();
        }
        _refreshQueue.clear();

        if (_authToken != null) {
          err.requestOptions.headers['Authorization'] = 'Bearer $_authToken';
        }
        final retryResponse = await _dio.fetch(err.requestOptions);
        handler.resolve(retryResponse);
      } catch (e, st) {
        for (final completer in _refreshQueue) {
          completer.completeError(e, st);
        }
        _refreshQueue.clear();
        _authToken = null;
        await _secureStorage?.delete('access_token');
        await _secureStorage?.delete('refresh_token');
        try {
          onAuthFailure?.call();
        } catch (_) {
          // Authentication invalidation must not mask the original HTTP error.
        }
        handler.next(err);
      } finally {
        _isRefreshing = false;
      }
    } else {
      handler.next(err);
    }
  }

  bool _shouldSkipRefresh(String path) {
    return path == AuthEndpoints.refresh ||
        path == AuthEndpoints.parse ||
        path == UserEndpoints.login ||
        path == UserEndpoints.register ||
        path == UserEndpoints.logout;
  }

  Future<void> _storeTokenResponse(dynamic body) async {
    if (body is! Map<String, dynamic> ||
        body['data'] is! Map<String, dynamic>) {
      return;
    }
    final tokenData = body['data'] as Map<String, dynamic>;
    final accessToken = tokenData['accessToken'] as String?;
    final refreshToken = tokenData['refreshToken'] as String?;
    if (accessToken != null && accessToken.isNotEmpty) {
      _authToken = accessToken;
      await _secureStorage?.write('access_token', accessToken);
    }
    if (refreshToken != null && refreshToken.isNotEmpty) {
      await _secureStorage?.write('refresh_token', refreshToken);
    }
  }
}
