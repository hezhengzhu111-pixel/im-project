import 'dart:async';
import 'package:dio/dio.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:im_core/core.dart';

/// Mobile HTTP client adapter using Dio with token-based auth.
///
/// Unlike the web adapter which relies on cookies, mobile stores JWT
/// tokens in secure storage and attaches them as Bearer headers.
class MobileNetworkService implements HttpClientPort {
  MobileNetworkService({
    required String baseUrl,
    FlutterSecureStorage? secureStorage,
  })  : _secureStorage = secureStorage ?? const FlutterSecureStorage(),
        _dio = Dio(BaseOptions(
          baseUrl: baseUrl,
          connectTimeout: const Duration(seconds: 15),
          receiveTimeout: const Duration(seconds: 15),
        )) {
    _authInterceptor = _AuthInterceptor(_dio, _secureStorage);
    _dio.interceptors.add(_authInterceptor);
  }

  final Dio _dio;
  final FlutterSecureStorage _secureStorage;
  late final _AuthInterceptor _authInterceptor;

  @override
  String get baseUrl => _dio.options.baseUrl;

  @override
  void setAuthToken(String? token) {
    _authInterceptor.accessToken = token;
  }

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
    final response = await _dio.post<Map<String, dynamic>>(path, data: body);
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

  ApiResponse<T> _parseResponse<T>(
    Response<Map<String, dynamic>> response,
    T Function(Map<String, dynamic>) fromJson,
  ) {
    final data = response.data!;
    final code = data['code'] as int? ?? 0;
    final message = data['message'] as String? ?? '';
    final success = data['success'] as bool?;

    // Reject non-success responses (match web httpClient behavior).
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

/// Interceptor that attaches the Bearer token from secure storage and
/// handles 401 refresh flow.
class _AuthInterceptor extends Interceptor {
  _AuthInterceptor(this._dio, this._secureStorage);
  final Dio _dio;
  final FlutterSecureStorage _secureStorage;
  bool _isRefreshing = false;
  String? accessToken;
  final List<Completer<void>> _refreshQueue = [];

  @override
  void onRequest(
    RequestOptions options,
    RequestInterceptorHandler handler,
  ) async {
    final isRefresh = options.path == AuthEndpoints.refresh;
    final token = isRefresh
        ? await _secureStorage.read(key: 'refresh_token')
        : accessToken ?? await _secureStorage.read(key: 'access_token');
    if (token != null && token.isNotEmpty) {
      options.headers['Authorization'] = 'Bearer $token';
    }
    if (options.path == UserEndpoints.logout) {
      final refreshToken = await _secureStorage.read(key: 'refresh_token');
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

      // Serialize concurrent refresh attempts.
      if (_isRefreshing) {
        final completer = Completer<void>();
        _refreshQueue.add(completer);
        try {
          await completer.future;
        } catch (_) {
          handler.next(err);
          return;
        }

        // Retry the original request after the shared refresh completes.
        try {
          final newToken = await _secureStorage.read(key: 'access_token');
          if (newToken != null) {
            accessToken = newToken;
            err.requestOptions.headers['Authorization'] = 'Bearer $newToken';
          }
          final response = await _dio.fetch<Map<String, dynamic>>(
            err.requestOptions,
          );
          handler.resolve(response);
          return;
        } catch (e) {
          handler.next(err);
          return;
        }
      }

      _isRefreshing = true;
      try {
        final refreshToken = await _secureStorage.read(key: 'refresh_token');
        if (refreshToken == null || refreshToken.isEmpty) {
          throw Exception('No refresh token available');
        }

        final response = await _dio.post<Map<String, dynamic>>(
          AuthEndpoints.refresh,
          data: <String, dynamic>{},
          options: Options(
            headers: {'Authorization': 'Bearer $refreshToken'},
          ),
        );

        await _storeTokenResponse(response.data);

        for (final completer in _refreshQueue) {
          completer.complete();
        }
        _refreshQueue.clear();

        final newToken = await _secureStorage.read(key: 'access_token');
        if (newToken != null) {
          accessToken = newToken;
          err.requestOptions.headers['Authorization'] = 'Bearer $newToken';
        }
        final retryResponse = await _dio.fetch<Map<String, dynamic>>(
          err.requestOptions,
        );
        handler.resolve(retryResponse);
      } catch (e, st) {
        for (final completer in _refreshQueue) {
          completer.completeError(e, st);
        }
        _refreshQueue.clear();
        // Clear invalid tokens on refresh failure.
        await _secureStorage.delete(key: 'access_token');
        await _secureStorage.delete(key: 'refresh_token');
        accessToken = null;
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
      this.accessToken = accessToken;
      await _secureStorage.write(key: 'access_token', value: accessToken);
    }
    if (refreshToken != null && refreshToken.isNotEmpty) {
      await _secureStorage.write(key: 'refresh_token', value: refreshToken);
    }
  }
}
