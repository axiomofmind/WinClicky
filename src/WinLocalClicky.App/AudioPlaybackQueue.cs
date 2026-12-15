using System.IO;
using NAudio.Wave;

namespace WinLocalClicky.App;

public sealed class AudioPlaybackQueue : IDisposable
{
    private readonly object _gate = new();
    private readonly Queue<byte[]> _queue = new();
    private bool _isPlaying;
    private bool _disposed;
    private DateTime _lastPlaybackEndedUtc = DateTime.MinValue;
    private WaveOutEvent? _output;
    private WaveFileReader? _reader;
    private MemoryStream? _stream;

    public bool IsRecentlyActive(TimeSpan tail)
    {
        lock (_gate)
        {
            return _isPlaying || (DateTime.UtcNow - _lastPlaybackEndedUtc) <= tail;
        }
    }

    public void Enqueue(byte[] wavBytes)
    {
        if (wavBytes.Length == 0)
        {
            return;
        }

        lock (_gate)
        {
            ThrowIfDisposed();
            _queue.Enqueue(wavBytes);
            if (_isPlaying)
            {
                return;
            }

            _isPlaying = true;
            _ = PlayLoopAsync();
        }
    }

    public void Stop()
    {
        lock (_gate)
        {
            _queue.Clear();
            _output?.Stop();
            DisposeCurrentPlayback();
            _isPlaying = false;
            _lastPlaybackEndedUtc = DateTime.UtcNow;
        }
    }

    private async Task PlayLoopAsync()
    {
        while (true)
        {
            byte[]? wavBytes;
            lock (_gate)
            {
                if (_disposed || _queue.Count == 0)
                {
                    _isPlaying = false;
                    _lastPlaybackEndedUtc = DateTime.UtcNow;
                    return;
                }

                wavBytes = _queue.Dequeue();
            }

            try
            {
                await PlayOneAsync(wavBytes);
            }
            catch
            {
                // Playback failures should not prevent later queued clips from playing.
            }
        }
    }

    private async Task PlayOneAsync(byte[] wavBytes)
    {
        var completion = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        MemoryStream stream;
        WaveFileReader reader;
        WaveOutEvent output;

        lock (_gate)
        {
            if (_disposed)
            {
                completion.SetResult();
                return;
            }

            DisposeCurrentPlayback();
            stream = new MemoryStream(wavBytes);
            reader = new WaveFileReader(stream);
            output = new WaveOutEvent();
            output.Init(reader);
            output.PlaybackStopped += (_, _) => completion.TrySetResult();
            _stream = stream;
            _reader = reader;
            _output = output;
            output.Play();
        }

        await completion.Task;

        lock (_gate)
        {
            if (_output == output)
            {
                DisposeCurrentPlayback();
            }
            else
            {
                output.Dispose();
                reader.Dispose();
                stream.Dispose();
            }
        }
    }

    private void DisposeCurrentPlayback()
    {
        _output?.Dispose();
        _reader?.Dispose();
        _stream?.Dispose();
        _output = null;
        _reader = null;
        _stream = null;
    }

    private void ThrowIfDisposed()
    {
        if (_disposed)
        {
            throw new ObjectDisposedException(nameof(AudioPlaybackQueue));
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
            _queue.Clear();
            DisposeCurrentPlayback();
        }
    }
}
