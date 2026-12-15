using System.IO;
using NAudio.Wave;

namespace WinLocalClicky.App;

public sealed class MicrophoneRecorder : IDisposable
{
    private readonly object _gate = new();
    private WaveInEvent? _waveIn;
    private WaveFileWriter? _writer;
    private MemoryStream? _stream;
    private TaskCompletionSource<byte[]>? _stopCompletion;

    public bool IsRecording { get; private set; }

    public void Start()
    {
        lock (_gate)
        {
            if (IsRecording)
            {
                return;
            }

            _stream = new MemoryStream();
            var format = new WaveFormat(16000, 16, 1);
            _writer = new WaveFileWriter(_stream, format);
            _stopCompletion = new TaskCompletionSource<byte[]>(TaskCreationOptions.RunContinuationsAsynchronously);

            _waveIn = new WaveInEvent
            {
                WaveFormat = format,
                BufferMilliseconds = 50,
            };
            _waveIn.DataAvailable += OnDataAvailable;
            _waveIn.RecordingStopped += OnRecordingStopped;
            _waveIn.StartRecording();
            IsRecording = true;
        }
    }

    public Task<byte[]> StopAsync()
    {
        lock (_gate)
        {
            if (!IsRecording || _waveIn is null || _stopCompletion is null)
            {
                return Task.FromResult(Array.Empty<byte>());
            }

            _waveIn.StopRecording();
            return _stopCompletion.Task;
        }
    }

    private void OnDataAvailable(object? sender, WaveInEventArgs e)
    {
        lock (_gate)
        {
            _writer?.Write(e.Buffer, 0, e.BytesRecorded);
            _writer?.Flush();
        }
    }

    private void OnRecordingStopped(object? sender, StoppedEventArgs e)
    {
        TaskCompletionSource<byte[]>? completion;
        byte[] wavBytes = [];

        lock (_gate)
        {
            IsRecording = false;
            completion = _stopCompletion;

            _waveIn?.Dispose();
            _waveIn = null;

            _writer?.Dispose();
            _writer = null;

            if (_stream is not null)
            {
                wavBytes = _stream.ToArray();
                _stream.Dispose();
                _stream = null;
            }

            _stopCompletion = null;
        }

        if (e.Exception is not null)
        {
            completion?.TrySetException(e.Exception);
        }
        else
        {
            completion?.TrySetResult(wavBytes);
        }
    }

    public void Dispose()
    {
        lock (_gate)
        {
            _waveIn?.Dispose();
            _writer?.Dispose();
            _stream?.Dispose();
            _waveIn = null;
            _writer = null;
            _stream = null;
            IsRecording = false;
        }
    }
}
