using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Threading.Tasks;

internal static class SpecialistHost
{
    private static string Quote(string value) { return "\"" + value + "\""; }

    private static void CopyFrames(Stream input, Stream output, int limit)
    {
        var source = new BinaryReader(input);
        var destination = new BinaryWriter(output);
        while (true)
        {
            byte[] header = source.ReadBytes(4);
            if (header.Length == 0)
                return;
            if (header.Length != 4)
                throw new EndOfStreamException("Incomplete native message header.");
            int size = BitConverter.ToInt32(header, 0);
            if (size <= 0 || size > limit)
                throw new InvalidDataException("Invalid native message size.");
            byte[] body = source.ReadBytes(size);
            if (body.Length != size)
                throw new EndOfStreamException("Incomplete native message.");
            destination.Write(header);
            destination.Write(body);
            destination.Flush();
        }
    }

    private static int Main()
    {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        string project = Path.GetFullPath(Path.Combine(folder, ".."));
        string log = Path.Combine(folder, "native-host.log");
        try
        {
            string executable = Assembly.GetExecutingAssembly().Location;
            string[] config = File.ReadAllLines(Path.ChangeExtension(executable, ".runtime.txt"));
            var start = new ProcessStartInfo(config[0], "-u " + Quote(
                Path.Combine(project, "specialist_agent", "native_host.py")));
            if (config.Length > 1 && config[1].Length > 0)
                start.Arguments += " --sqlite-path " + Quote(config[1]);
            if (config.Length > 2 && config[2].Length > 0)
                start.Arguments += " --response-model " + Quote(config[2]);
            start.WorkingDirectory = project;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.RedirectStandardInput = true;
            start.RedirectStandardOutput = true;
            start.RedirectStandardError = true;
            using (Process python = Process.Start(start))
            {
                Task<string> errors = python.StandardError.ReadToEndAsync();
                Task responses = Task.Run(() => CopyFrames(
                    python.StandardOutput.BaseStream, Console.OpenStandardOutput(), 1048576));
                try
                {
                    CopyFrames(Console.OpenStandardInput(), python.StandardInput.BaseStream, 2500000);
                }
                finally
                {
                    python.StandardInput.Close();
                }
                responses.GetAwaiter().GetResult();
                python.WaitForExit();
                string diagnostics = errors.GetAwaiter().GetResult();
                if (diagnostics.Length > 0)
                    File.AppendAllText(log, diagnostics);
                return python.ExitCode;
            }
        }
        catch (Exception error)
        {
            File.AppendAllText(log, error.ToString() + Environment.NewLine);
            return 1;
        }
    }
}
