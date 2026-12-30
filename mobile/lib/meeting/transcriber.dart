import 'dart:async';

import 'package:speech_to_text/speech_recognition_result.dart';
import 'package:speech_to_text/speech_to_text.dart';

import '../services/voice.dart';

class TranscriptEvent {
  TranscriptEvent.partial(this.text) : kind = 'partial';
  TranscriptEvent.finalText(this.text) : kind = 'final';
  TranscriptEvent.status(this.text) : kind = 'status';
  TranscriptEvent.error(this.text) : kind = 'error';

  final String kind;
  final String text;
}

/// Lite continuous speech-to-text for meetings. Uses the phone's own recognizer — on-device when the phone has an
/// offline model (Android 13+ / iOS), so it keeps working without internet — and restarts it after every pause,
/// because platform recognizers stop at silence. Emits partial hypotheses and final segments.
class MeetingTranscriber {
  MeetingTranscriber({this.preferOffline = true, this.localeId});

  final bool preferOffline;
  final String? localeId;
  final StreamController<TranscriptEvent> _events = StreamController<TranscriptEvent>.broadcast();
  bool _running = false;
  bool _offline = true;
  String _partial = '';
  Timer? _restart;
  int _failures = 0;

  Stream<TranscriptEvent> get events => _events.stream;
  bool get running => _running;

  /// True when recognition runs on the device (no audio leaves the phone).
  bool get onDevice => _offline && preferOffline;

  Future<bool> start() async {
    if (_running) return true;
    if (!await SpeechHub.ensureReady()) {
      _events.add(TranscriptEvent.error('Speech recognition is not available (microphone permission?).'));
      return false;
    }
    if (SpeechHub.owner == 'chat') await SpeechHub.stt.stop();
    SpeechHub.owner = 'meeting';
    SpeechHub.onStatus = _onStatus;
    SpeechHub.onError = (e) {
      if (!_running) return;
      // no on-device model for this language → fall back to the online recognizer once
      if (_offline && preferOffline && (e.errorMsg.contains('language') || e.errorMsg.contains('not_supported'))) {
        _offline = false;
        _events.add(TranscriptEvent.status('Offline recognition is not available on this phone; using online.'));
      } else if (e.errorMsg != 'error_no_match' && e.errorMsg != 'error_speech_timeout') {
        _failures++;
        if (_failures > 5) _events.add(TranscriptEvent.error('Recognizer error: ${e.errorMsg}'));
      }
      _scheduleRestart();
    };
    _running = true;
    _offline = preferOffline;
    await _listen();
    return true;
  }

  Future<void> _listen() async {
    if (!_running) return;
    try {
      await SpeechHub.stt.listen(
        onResult: _onResult,
        listenOptions: SpeechListenOptions(
          partialResults: true,
          onDevice: _offline && preferOffline,
          listenMode: ListenMode.dictation,
          cancelOnError: false,
          pauseFor: const Duration(seconds: 8),
          listenFor: const Duration(minutes: 10),
          localeId: localeId,
        ),
      );
    } catch (e) {
      _scheduleRestart(const Duration(seconds: 2));
    }
  }

  void _onResult(SpeechRecognitionResult r) {
    final text = r.recognizedWords.trim();
    if (r.finalResult) {
      _partial = '';
      if (text.isNotEmpty) {
        _failures = 0;
        _events.add(TranscriptEvent.finalText(text));
      }
    } else if (text != _partial) {
      _partial = text;
      _events.add(TranscriptEvent.partial(text));
    }
  }

  void _onStatus(String status) {
    if (!_running) return;
    if (status == 'done' || status == 'notListening') {
      if (_partial.isNotEmpty) {
        _events.add(TranscriptEvent.finalText(_partial)); // the recognizer stopped before finalising
        _partial = '';
      }
      _scheduleRestart();
    }
  }

  void _scheduleRestart([Duration delay = const Duration(milliseconds: 250)]) {
    if (!_running) return;
    _restart?.cancel();
    _restart = Timer(delay, () {
      if (_running && !SpeechHub.stt.isListening) _listen();
    });
  }

  Future<void> stop() async {
    _running = false;
    _restart?.cancel();
    if (SpeechHub.owner == 'meeting') {
      await SpeechHub.stt.stop();
      SpeechHub.owner = null;
    }
    if (_partial.isNotEmpty) {
      _events.add(TranscriptEvent.finalText(_partial));
      _partial = '';
    }
  }

  Future<void> dispose() async {
    await stop();
    await _events.close();
  }
}
