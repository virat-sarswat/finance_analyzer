using System;
using System.Diagnostics;
using System.ServiceProcess;
using System.IO;

namespace FinanceAnalyzer.Service
{
    public class FinanceAnalyzerService : ServiceBase
    {
        private Process _childProcess;
        private string _executable;
        private string _arguments;
        private string _workingDir;
        private string _logPath;

        public FinanceAnalyzerService(string serviceName, string executable, string[] argumentTokens, string workingDir)
        {
            this.ServiceName = serviceName;
            _executable = executable;
            // Each token was already split out cleanly (by the SCM's own argv parsing of
            // BinaryPathName, then this process's own argv) -- none of them contain a
            // literal `"` character, so a plain quote-if-it-has-spaces join is sufficient
            // and, unlike the old code, is being applied to genuinely separate tokens
            // instead of one already-blobbed-together string.
            System.Text.StringBuilder sb = new System.Text.StringBuilder();
            for (int i = 0; i < argumentTokens.Length; i++)
            {
                if (i > 0) sb.Append(" ");
                if (argumentTokens[i].IndexOf(' ') >= 0) sb.Append("\"").Append(argumentTokens[i]).Append("\"");
                else sb.Append(argumentTokens[i]);
            }
            _arguments = sb.ToString();
            _workingDir = workingDir;

            // Log to the same dir as the EXE
            _logPath = Path.Combine(Path.GetDirectoryName(System.Reflection.Assembly.GetExecutingAssembly().Location), "service_debug.log");
        }

        private void Log(string message)
        {
            try
            {
                File.AppendAllText(_logPath, string.Format("[{0}] [{1}] {2}{3}", DateTime.Now, this.ServiceName, message, Environment.NewLine));
            }
            catch { }
        }

        protected override void OnStart(string[] args)
        {
            Log(string.Format("Starting child process: {0} with args: {1} in: {2}", _executable, _arguments, _workingDir));
            try
            {
                if (!Directory.Exists(_workingDir))
                {
                    Log(string.Format("ERROR: Working directory does not exist: {0}", _workingDir));
                }

                ProcessStartInfo startInfo = new ProcessStartInfo
                {
                    FileName = _executable,
                    Arguments = _arguments,
                    WorkingDirectory = _workingDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = false,
                    RedirectStandardError = false
                };

                _childProcess = Process.Start(startInfo);
                if (_childProcess == null)
                {
                    Log("ERROR: Process.Start returned null.");
                }
                else
                {
                    Log(string.Format("Successfully started PID: {0}", _childProcess.Id));
                }
            }
            catch (Exception ex)
            {
                Log(string.Format("CRITICAL ERROR starting process: {0}{1}{2}", ex.Message, Environment.NewLine, ex.StackTrace));
                throw;
            }
        }

        protected override void OnStop()
        {
            Log("Stopping service and child processes...");
            if (_childProcess != null && !_childProcess.HasExited)
            {
                try
                {
                    Log(string.Format("Killing process tree for PID: {0}", _childProcess.Id));
                    KillProcessTree(_childProcess.Id);
                }
                catch (Exception ex)
                {
                    Log(string.Format("Error during stop: {0}", ex.Message));
                }
            }
        }

        private void KillProcessTree(int pid)
        {
            ProcessStartInfo psi = new ProcessStartInfo
            {
                FileName = "taskkill",
                Arguments = string.Format("/T /F /PID {0}", pid),
                CreateNoWindow = true,
                UseShellExecute = false
            };
            Process.Start(psi).WaitForExit();
        }

        public static void Main(string[] args)
        {
            // Expected args (all already split by the OS/SCM parser, one token
            // each -- no re-joining, no re-quoting):
            // [ServiceName] [Executable] [Arg1] [Arg2] ... [ArgN] [WorkingDir]
            if (args.Length < 3) return;

            string serviceName = args[0];
            string executable = args[1];
            string workingDir = args[args.Length - 1]; // last arg is always WorkingDir

            int childArgCount = args.Length - 3;
            string[] childArgs = new string[childArgCount];
            Array.Copy(args, 2, childArgs, 0, childArgCount);

            ServiceBase.Run(new FinanceAnalyzerService(serviceName, executable, childArgs, workingDir));
        }
    }
}
