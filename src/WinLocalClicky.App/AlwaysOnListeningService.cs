using System.IO;
using NAudio.Wave;

namespace WinLocalClicky.App;

public sealed class AlwaysOnListeningService : IDisposable
{
    private const int SampleRate = 16000;
    private const int BitsPerSample = 16;
    private const int Channels = 1;
    private const int BufferMilliseconds = 50;
    private const int SpeechStartMilliseconds = 100;
    private const int TrailingSilenceMilliseconds = 600;
    private const int MinimumSegmentMilliseconds = 450;
    private const int MaximumSegmentMilliseconds = 15000;
    private const int PreRollMilliseconds = 500;
    private const int LeadingSilenceMilliseconds = 150;
    private const double SpeechRmsThreshold = 0.012;

    private readonly object _gate = new();
    private readonly Queue<byte[]> _preRollBuffers = new();
    private readonly int _maxPreRollBuffers = Math.Max(1, PreRollMilliseconds / BufferMilliseconds);
    private WaveInEvent? _waveIn;
    private WaveFileWriter? _writer;
    private MemoryStream? _stream;
    private bool _disposed;
    private bool _isSpeechActive;
    private int _speechCandidateMs;
    private int _trailingSilenceMs;
    private int _segmentMs;

    public event EventHandler<string>? StateChanged;
    public event EventHandler<byte[]>? SpeechSegmentCompleted;

    public bool IsRunning { get; private set; }

    public void Start()
    {
        lock (_gate)
        {
            ThrowIfDisposed();
            if (IsRunning)
            {
                return;
            }

            ResetSegmentState();
            _waveIn = new WaveInEvent
            {
                WaveFormat = new WaveFormat(SampleRate, BitsPerSample, Channels),
                BufferMilliseconds = BufferMilliseconds,
            };
            _waveIn.DataAvailable += OnDataAvailable;
            _waveIn.RecordingStopped += OnRecordingStopped;
            _waveIn.StartRecording();
            IsRunning = true;
        }

        StateChanged?.Invoke(this, "Always-on");
    }

    public void Stop()
    {
        lock (_gate)
        {
            if (!IsRunning || _waveIn is null)
            {
                ResetSegmentState();
                return;
            }

            _waveIn.StopRecording();
        }
    }

    public void CancelCurrentSegment()
    {
        lock (_gate)
        {
            ResetSegmentState();
        }

        if (IsRunning)
        {
            StateChanged?.Invoke(this, "Always-on");
        }
    }

    private void OnDataAvailable(object? sender, WaveInEventArgs e)
    {
        byte[]? completedSegment = null;
        var state = "";

        lock (_gate)
        {
            if (!IsRunning)
            {
                return;
            }

            var buffer = e.Buffer[..e.BytesRecorded].ToArray();
            AddPreRoll(buffer);

            var isSpeech = CalculateRms(buffer, e.BytesRecorded) >= SpeechRmsThreshold;
            var startedOnThisBuffer = false;
            if (!_isSpeechActive)
            {
                if (isSpeech)
                {
                    _speechCandidateMs += BufferMilliseconds;
                    if (_speechCandidateMs >= SpeechStartMilliseconds)
                    {
                        StartSegment();
                        startedOnThisBuffer = true;
                        state = "Hearing speech";
                    }
                }
                else
                {
                    _speechCandidateMs = 0;
                }
            }

            if (_isSpeechActive)
            {
                if (!startedOnThisBuffer)
                {
                    _writer?.Write(buffer, 0, buffer.Length);
                    _writer?.Flush();
                    _segmentMs += BufferMilliseconds;
                }

                _trailingSilenceMs = isSpeech ? 0 : _trailingSilenceMs + BufferMilliseconds;

                if (_trailingSilenceMs >= TrailingSilenceMilliseconds || _segmentMs >= MaximumSegmentMilliseconds)
                {
                    completedSegment = CompleteSegment();
                    state = "Transcribing";
                }
            }
        }

        if (!string.IsNullOrWhiteSpace(state))
        {
            StateChanged?.Invoke(this, state);
        }

        if (completedSegment is { Length: > 0 })
        {
            SpeechSegmentCompleted?.Invoke(this, completedSegment);
        }
    }

    private void StartSegment()
    {
        _stream = new MemoryStream();
        _writer = new WaveFileWriter(_stream, new WaveFormat(SampleRate, BitsPerSample, Channels));
        var leadingSilenceBytes = SampleRate * Channels * (BitsPerSample / 8) * LeadingSilenceMilliseconds / 1000;
        _writer.Write(new byte[leadingSilenceBytes], 0, leadingSilenceBytes);
        foreach (var buffer in _preRollBuffers)
        {
            _writer.Write(buffer, 0, buffer.Length);
        }

        _isSpeechActive = true;
        _segmentMs = LeadingSilenceMilliseconds + (_preRollBuffers.Count * BufferMilliseconds);
        _trailingSilenceMs = 0;
    }

    private byte[] CompleteSegment()
    {
        _writer?.Dispose();
        _writer = null;

        byte[] wavBytes = [];
        if (_stream is not null)
        {
            wavBytes = _stream.ToArray();
            _stream.Dispose();
            _stream = null;
        }

        var durationMs = _segmentMs;
        ResetSegmentState();
        return durationMs >= MinimumSegmentMilliseconds ? wavBytes : [];
    }

    private void ResetSegmentState()
    {
        _writer?.Dispose();
        _stream?.Dispose();
        _writer = null;
        _stream = null;
        _preRollBuffers.Clear();
        _isSpeechActive = false;
        _speechCandidateMs = 0;
        _trailingSilenceMs = 0;
        _segmentMs = 0;
    }

    private void OnRecordingStopped(object? sender, StoppedEventArgs e)
    {
        lock (_gate)
        {
            IsRunning = false;
            _waveIn?.Dispose();
            _waveIn = null;
            ResetSegmentState();
        }

        StateChanged?.Invoke(this, "Stopped");
    }

    private void AddPreRoll(byte[] buffer)
    {
        _preRollBuffers.Enqueue(buffer);
        while (_preRollBuffers.Count > _maxPreRollBuffers)
        {
            _preRollBuffers.Dequeue();
        }
    }

    private static double CalculateRms(byte[] buffer, int bytesRecorded)
    {
        if (bytesRecorded < 2)
        {
            return 0;
        }

        double sumSquares = 0;
        var samples = bytesRecorded / 2;
        for (var index = 0; index < bytesRecorded - 1; index += 2)
        {
            var sample = BitConverter.ToInt16(buffer, index) / 32768.0;
            sumSquares += sample * sample;
        }

        return Math.Sqrt(sumSquares / samples);
    }

    private void ThrowIfDisposed()
    {
        if (_disposed)
        {
            throw new ObjectDisposedException(nameof(AlwaysOnListeningService));
        }
    }

    public void Dispose()
    {
        lock (_gate)
        {
            if (_disposed)
            {
                return;
            }

            _disposed = true;
            _waveIn?.Dispose();
            _waveIn = null;
            ResetSegmentState();
            IsRunning = false;
        }
    }
}
