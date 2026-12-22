using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

internal sealed class SetupWindow : Form
{
    private static readonly Color Ground = ColorTranslator.FromHtml("#231a16");
    private static readonly Color Shadow = ColorTranslator.FromHtml("#17110f");
    private static readonly Color Panel = ColorTranslator.FromHtml("#201713");
    private static readonly Color Recess = ColorTranslator.FromHtml("#191210");
    private static readonly Color Rule = ColorTranslator.FromHtml("#624731");
    private static readonly Color Inset = ColorTranslator.FromHtml("#3c2b21");
    private static readonly Color Bronze = ColorTranslator.FromHtml("#8c6644");
    private static readonly Color Paper = ColorTranslator.FromHtml("#f5e8d3");
    private static readonly Color Muted = ColorTranslator.FromHtml("#c9b9a7");
    private static readonly Color Gold = ColorTranslator.FromHtml("#e4bd85");
    private static readonly Color Green = ColorTranslator.FromHtml("#c4d5a5");
    private static readonly Color Warning = ColorTranslator.FromHtml("#f0afa0");
    private const int WindowWidth = 556;
    private const int ContentLeft = 32;
    private const int ContentWidth = WindowWidth - 2 * ContentLeft;
    private const int HeaderBottom = 113;
    private const int FolderTop = 209;
    private const string InstallationHeading = "Connect your game";
    private const string InstallationScope = "Setup installs the Camp Atlas exporter and adds BG3 Script Extender if needed.";

    private readonly AtlasInstaller installer;
    private readonly SetupOptions options;
    private readonly PictureBox logo;
    private readonly Label instruction, scope, gameFolder, status;
    private readonly Panel folderPanel;
    private readonly Button install, close;
    private readonly LinkLabel browse, automatic, details;
    private readonly TextBox log;
    private readonly ProgressBar progress;
    private readonly ToolTip tips;
    private readonly float layoutScale;
    private readonly Font bodyFont, emphasisFont, titleFont, headingFont;
    private readonly Bitmap grain;
    private string gameData, app;
    private bool busy, waitingForGame;
    private int footerTop;
    private CancellationTokenSource preflight;
    internal int Result { get; private set; }

    internal SetupWindow(AtlasInstaller installer, SetupOptions options)
    {
        this.installer = installer;
        this.options = options;
        Result = 2;

        // The setup process is system-DPI aware. Scale every 96-DPI bound once.
        using (var screen = Graphics.FromHwnd(IntPtr.Zero)) layoutScale = screen.DpiX / 96F;
        SuspendLayout();
        Text = "Camp Atlas Setup";
        bodyFont = new Font("Segoe UI", 10F);
        emphasisFont = new Font("Segoe UI Semibold", 10F);
        titleFont = new Font("Georgia", 29F);
        headingFont = new Font("Georgia", 17F);
        Font = bodyFont;
        AutoScaleMode = AutoScaleMode.None;
        StartPosition = FormStartPosition.CenterScreen;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        BackColor = SystemInformation.HighContrast ? SystemColors.Window : Ground;
        ForeColor = SystemInformation.HighContrast ? SystemColors.WindowText : Paper;
        ResizeRedraw = true;
        DoubleBuffered = true;
        grain = MakeGrain();

        using (var payload = Setup.OpenPayload())
        using (var image = Setup.ReadEntries(payload)[Setup.LogoPath].Open())
        using (var bytes = new MemoryStream())
        {
            image.CopyTo(bytes);
            bytes.Position = 0;
            using (var source = Image.FromStream(bytes))
                logo = new PictureBox { Image = new Bitmap(source), SizeMode = PictureBoxSizeMode.Zoom, TabStop = false };
        }
        using (var icon = Setup.Resource("Icon"))
        using (var original = new Icon(icon)) Icon = (Icon)original.Clone();

        logo.BackColor = Color.Transparent;
        Place(this, logo, 32, 24, 71, 71);
        var title = new Label { Text = "Camp Atlas", Font = titleFont, BackColor = Color.Transparent };
        Place(this, title, 121, 25, 400, 52);
        Place(this, new Label { Text = "Baldur’s Gate 3 campaign companion", ForeColor = TextColor(Gold),
            BackColor = Color.Transparent }, 124, 77, 395, 23);

        instruction = new Label
        {
            Text = InstallationHeading,
            Font = headingFont,
            BackColor = Color.Transparent,
            UseMnemonic = false
        };
        Place(this, instruction, ContentLeft, 131, ContentWidth, 33);
        scope = new Label
        {
            Text = InstallationScope,
            BackColor = Color.Transparent,
            ForeColor = TextColor(Muted),
            AutoEllipsis = true,
            UseMnemonic = false
        };
        Place(this, scope, ContentLeft, 171, ContentWidth, 38);

        folderPanel = new Panel { BackColor = SystemInformation.HighContrast ? SystemColors.Window : Panel };
        folderPanel.Paint += (sender, args) => DrawFolderFrame(args.Graphics, folderPanel.ClientRectangle);
        Place(this, folderPanel, ContentLeft, FolderTop, ContentWidth, 68);
        Place(folderPanel, new Label { Text = "Game folder", Font = emphasisFont }, 14, 12, 110, 21);
        browse = Link("Choose folder…");
        browse.AccessibleName = "Choose game folder";
        browse.TabIndex = 2;
        browse.TextAlign = ContentAlignment.TopRight;
        browse.Click += ChooseFolder;
        Place(folderPanel, browse, 355, 12, 124, 21);
        automatic = Link("Detect automatically");
        automatic.TabIndex = 1;
        automatic.TextAlign = ContentAlignment.TopRight;
        automatic.Click += (sender, args) => { browse.Focus(); SetGameFolder(null); };
        Place(folderPanel, automatic, 171, 12, 170, 21);
        gameFolder = new PathLabel { ForeColor = TextColor(Muted) };
        Place(folderPanel, gameFolder, 17, 39, 458, 22);

        status = new Label
        {
            Text = options.NoOpen ? "First setup may download required tools."
                : "First setup may download required tools. Your map opens when setup finishes.",
            ForeColor = TextColor(Muted), BackColor = Color.Transparent, AutoEllipsis = true, UseMnemonic = false,
            AccessibleRole = AccessibleRole.StaticText
        };
        Controls.Add(status);
        progress = new ProgressBar
        {
            AccessibleName = "Setup progress", MarqueeAnimationSpeed = 27, Style = ProgressBarStyle.Marquee, Visible = false
        };
        Controls.Add(progress);

        details = Link("Show details");
        details.Visible = false;
        details.Click += (sender, args) => SetDetails(!log.Visible);
        details.TextAlign = ContentAlignment.MiddleLeft;
        Controls.Add(details);

        close = new SetupButton(false) { Text = "Close", Font = emphasisFont, DialogResult = DialogResult.Cancel };
        close.Click += (sender, args) => Close();
        Controls.Add(close);
        install = new SetupButton(true) { Text = "Install Camp Atlas", Font = emphasisFont };
        install.Click += StartInstallation;
        Controls.Add(install);

        log = new TextBox
        {
            Name = "SetupDetails", AccessibleName = "Setup details", Multiline = true, WordWrap = true,
            ReadOnly = true, ScrollBars = ScrollBars.Vertical, BorderStyle = BorderStyle.FixedSingle,
            BackColor = SystemInformation.HighContrast ? SystemColors.Window : Recess, ForeColor = TextColor(Paper), Visible = false
        };
        Controls.Add(log);
        tips = new ToolTip();
        SetGameFolder(options.GameData);
        SetDetails(false);
        AcceptButton = install;
        CancelButton = close;
        Shown += (sender, args) => install.Focus();
        FormClosing += (sender, args) =>
        {
            if (!busy) return;
            args.Cancel = true;
            if (preflight != null) preflight.Cancel();
        };
        ResumeLayout(true);
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int length);

    protected override void OnHandleCreated(EventArgs args)
    {
        base.OnHandleCreated(args);
        if (SystemInformation.HighContrast) return;
        const int useImmersiveDarkMode = 20;
        int enabled = 1;
        DwmSetWindowAttribute(Handle, useImmersiveDarkMode, ref enabled, sizeof(int));
    }

    protected override void OnPaintBackground(PaintEventArgs args)
    {
        if (SystemInformation.HighContrast || grain == null || ClientSize.Width <= ScaleLayout(32) || ClientSize.Height <= ScaleLayout(32))
        {
            base.OnPaintBackground(args);
            return;
        }

        var surface = ClientRectangle;
        var graphics = args.Graphics;
        using (var backdrop = new LinearGradientBrush(surface, Ground, Shadow, LinearGradientMode.ForwardDiagonal))
            graphics.FillRectangle(backdrop, surface);
        var header = new Rectangle(ScaleLayout(13), ScaleLayout(12), surface.Width - ScaleLayout(26), ScaleLayout(HeaderBottom - 12));
        using (var light = new LinearGradientBrush(header, Color.FromArgb(53, 38, 29), Ground, LinearGradientMode.ForwardDiagonal))
            graphics.FillRectangle(light, header);
        using (var leather = new TextureBrush(grain)) graphics.FillRectangle(leather, surface);

        var frame = Rectangle.Inflate(surface, -ScaleLayout(11), -ScaleLayout(10));
        frame.Width--;
        frame.Height--;
        using (var edge = new Pen(Rule)) graphics.DrawRectangle(edge, frame);
        frame.Inflate(-ScaleLayout(3), -ScaleLayout(3));
        using (var etched = new Pen(Inset)) graphics.DrawRectangle(etched, frame);
        using (var corner = new Pen(Bronze))
        {
            DrawCorner(graphics, corner, frame.Left, frame.Top, 1, 1);
            DrawCorner(graphics, corner, frame.Right, frame.Top, -1, 1);
            DrawCorner(graphics, corner, frame.Left, frame.Bottom, 1, -1);
            DrawCorner(graphics, corner, frame.Right, frame.Bottom, -1, -1);
        }

        var emblem = new Rectangle(ScaleLayout(31), ScaleLayout(23), ScaleLayout(73), ScaleLayout(73));
        using (var shade = new SolidBrush(Recess)) graphics.FillRectangle(shade, emblem);
        using (var rim = new Pen(Bronze)) graphics.DrawRectangle(rim, emblem);
        DrawRule(graphics, HeaderBottom, true);
        if (footerTop > 0) DrawRule(graphics, footerTop, false);
    }

    private void DrawCorner(Graphics graphics, Pen pen, int x, int y, int horizontal, int vertical)
    {
        int length = ScaleLayout(15);
        int inset = ScaleLayout(5);
        graphics.DrawLines(pen, new[] { new Point(x, y + vertical * length), new Point(x, y + vertical * inset),
            new Point(x + horizontal * inset, y), new Point(x + horizontal * length, y) });
    }

    private void DrawRule(Graphics graphics, int top, bool engraved)
    {
        int y = ScaleLayout(top);
        int left = ScaleLayout(ContentLeft);
        int right = ScaleLayout(WindowWidth - ContentLeft);
        using (var shadow = new Pen(Shadow)) graphics.DrawLine(shadow, left, y + 1, right, y + 1);
        using (var line = new Pen(engraved ? Bronze : Rule)) graphics.DrawLine(line, left, y, right, y);
        if (!engraved) return;
        int center = ClientSize.Width / 2;
        int radius = ScaleLayout(4);
        using (var fill = new SolidBrush(Ground))
        using (var edge = new Pen(Bronze))
        {
            var diamond = new[] { new Point(center, y - radius), new Point(center + radius, y),
                new Point(center, y + radius), new Point(center - radius, y) };
            graphics.FillPolygon(fill, diamond);
            graphics.DrawPolygon(edge, diamond);
        }
    }

    private void DrawFolderFrame(Graphics graphics, Rectangle bounds)
    {
        ControlPaint.DrawBorder(graphics, bounds, SystemInformation.HighContrast ? SystemColors.WindowText : Rule, ButtonBorderStyle.Solid);
        if (SystemInformation.HighContrast) return;
        int inset = ScaleLayout(3);
        bounds.Inflate(-inset, -inset);
        using (var line = new Pen(Inset)) graphics.DrawRectangle(line, bounds);
    }

    private static Bitmap MakeGrain()
    {
        var texture = new Bitmap(64, 64);
        var random = new Random(23);
        for (int y = 0; y < texture.Height; y++)
        {
            for (int x = 0; x < texture.Width; x++)
            {
                int grain = random.Next(8);
                texture.SetPixel(x, y, grain > 3 ? Color.FromArgb(grain - 3, 208, 159, 113) : Color.FromArgb(2 * grain, 0, 0, 0));
            }
        }
        return texture;
    }

    private void Place(Control parent, Control control, int x, int y, int width, int height)
    {
        parent.Controls.Add(control);
        SetBounds(control, x, y, width, height);
    }

    private void SetBounds(Control control, int x, int y, int width, int height)
    {
        control.SetBounds(ScaleLayout(x), ScaleLayout(y), ScaleLayout(width), ScaleLayout(height));
    }

    private int ScaleLayout(int value) { return (int)Math.Round(value * layoutScale); }

    private static Color TextColor(Color color)
    {
        return SystemInformation.HighContrast ? SystemColors.WindowText : color;
    }

    private static LinkLabel Link(string text)
    {
        bool highContrast = SystemInformation.HighContrast;
        var link = highContrast ? SystemColors.HotTrack : Gold;
        return new LinkLabel
        {
            Text = text, LinkColor = link, VisitedLinkColor = link, ActiveLinkColor = TextColor(Paper),
            DisabledLinkColor = highContrast ? SystemColors.GrayText : Muted, BackColor = Color.Transparent,
            TabStop = true, LinkBehavior = highContrast ? LinkBehavior.AlwaysUnderline : LinkBehavior.HoverUnderline
        };
    }

    private sealed class SetupButton : Button
    {
        private static readonly Color PrimaryFace = ColorTranslator.FromHtml("#6b3429");
        private static readonly Color PrimaryShade = ColorTranslator.FromHtml("#462019");
        private static readonly Color PrimaryHover = ColorTranslator.FromHtml("#824334");
        private static readonly Color SecondaryFace = ColorTranslator.FromHtml("#33261e");
        private static readonly Color SecondaryHover = ColorTranslator.FromHtml("#443326");
        private readonly bool primary;
        private bool hovered, armed, spaceDown;

        internal SetupButton(bool primary)
        {
            this.primary = primary;
            FlatStyle = SystemInformation.HighContrast ? FlatStyle.System : FlatStyle.Flat;
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            if (SystemInformation.HighContrast) { base.OnPaint(args); return; }
            var bounds = ClientRectangle;
            if (bounds.Width == 0 || bounds.Height == 0) return;
            bool pressed = Enabled && (spaceDown || (armed && hovered));
            Color upper = primary ? (hovered ? PrimaryHover : PrimaryFace) : (hovered ? SecondaryHover : SecondaryFace);
            Color lower = primary ? PrimaryShade : Ground;
            if (!Enabled) { upper = Panel; lower = Recess; }
            using (var face = new LinearGradientBrush(bounds, pressed ? lower : upper, pressed ? upper : lower, LinearGradientMode.Vertical))
                args.Graphics.FillRectangle(face, bounds);

            Color rim = !Enabled ? Rule : primary ? Bronze : Rule;
            ControlPaint.DrawBorder(args.Graphics, bounds, rim, ButtonBorderStyle.Solid);
            int inset = Math.Max(2, (int)Math.Round(args.Graphics.DpiX / 48F));
            var bevel = Rectangle.Inflate(bounds, -inset, -inset);
            using (var edge = new Pen(Enabled && primary ? Color.FromArgb(120, Gold) : Inset))
                args.Graphics.DrawRectangle(edge, bevel);
            if (Enabled && Focused)
            {
                var focus = Rectangle.Inflate(bevel, -inset, -inset);
                using (var marker = new Pen(Gold) { DashStyle = DashStyle.Dot }) args.Graphics.DrawRectangle(marker, focus);
            }

            if (pressed) bounds.Offset(0, 1);
            TextRenderer.DrawText(args.Graphics, Text, Font, bounds, Enabled ? Paper : Muted,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
        }

        protected override void OnMouseEnter(EventArgs args) { hovered = true; base.OnMouseEnter(args); Invalidate(); }
        protected override void OnMouseLeave(EventArgs args) { hovered = false; base.OnMouseLeave(args); Invalidate(); }
        protected override void OnMouseDown(MouseEventArgs args) { armed = args.Button == MouseButtons.Left; base.OnMouseDown(args); Invalidate(); }
        protected override void OnMouseUp(MouseEventArgs args) { armed = false; base.OnMouseUp(args); Invalidate(); }
        protected override void OnMouseCaptureChanged(EventArgs args) { if (!Capture) armed = false; base.OnMouseCaptureChanged(args); Invalidate(); }
        protected override void OnKeyDown(KeyEventArgs args) { if (args.KeyCode == Keys.Space) spaceDown = true; base.OnKeyDown(args); Invalidate(); }
        protected override void OnKeyUp(KeyEventArgs args) { if (args.KeyCode == Keys.Space) spaceDown = false; base.OnKeyUp(args); Invalidate(); }
        protected override void OnLostFocus(EventArgs args) { spaceDown = false; base.OnLostFocus(args); Invalidate(); }
    }

    private void SetGameFolder(string value)
    {
        gameData = value;
        gameFolder.Text = value ?? "Detected automatically during setup";
        gameFolder.AccessibleName = "Game folder: " + gameFolder.Text;
        tips.SetToolTip(gameFolder, value);
        automatic.Visible = value != null;
    }

    private sealed class PathLabel : Label
    {
        protected override void OnPaint(PaintEventArgs args)
        {
            const TextFormatFlags flags = TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine | TextFormatFlags.NoPadding;
            string text = Text;
            if (TextRenderer.MeasureText(args.Graphics, text, Font, Size.Empty, flags).Width > Width)
            {
                int separator = text.TrimEnd(Path.DirectorySeparatorChar).LastIndexOf(Path.DirectorySeparatorChar);
                int parent = separator > 0 ? text.LastIndexOf(Path.DirectorySeparatorChar, separator - 1) : -1;
                if (parent > 0) text = Path.GetPathRoot(text) + "…" + text.Substring(parent);
            }
            TextRenderer.DrawText(args.Graphics, text, Font, ClientRectangle, ForeColor, flags | TextFormatFlags.PathEllipsis);
        }
    }

    private void ChooseFolder(object sender, EventArgs args)
    {
        using (var picker = new FolderBrowserDialog
        {
            Description = "Choose the Baldur’s Gate 3 installation folder or its Data folder.",
            ShowNewFolderButton = false,
            SelectedPath = Directory.Exists(gameData) ? gameData : ""
        })
        {
            if (picker.ShowDialog(this) == DialogResult.OK) SetGameFolder(picker.SelectedPath);
        }
    }

    private void SetDetails(bool expanded)
    {
        footerTop = waitingForGame ? 252 : app == null ? 346 : 254;
        int actionTop = footerTop + 14;
        int statusTop = waitingForGame ? 211 : app == null ? 290 : 208;
        SetBounds(status, ContentLeft, statusTop, ContentWidth, footerTop - statusTop - 12);
        SetBounds(progress, ContentLeft, footerTop - 8, ContentWidth, 4);
        SetBounds(details, ContentLeft, actionTop, 150, 39);
        SetBounds(close, waitingForGame ? 424 : 243, actionTop, 100, 39);
        SetBounds(install, 355, actionTop, 169, 39);
        int compactHeight = ScaleLayout(actionTop + 55);
        var work = expanded ? Screen.FromControl(this).WorkingArea : Rectangle.Empty;
        int availableHeight = work.Height - (Height - ClientSize.Height) - compactHeight - ScaleLayout(16);
        int logHeight = Math.Max(ScaleLayout(34), Math.Min(ScaleLayout(160), availableHeight));
        log.SetBounds(ScaleLayout(ContentLeft), compactHeight, ScaleLayout(ContentWidth), logHeight);
        ClientSize = new Size(ScaleLayout(WindowWidth), expanded ? log.Bottom + ScaleLayout(16) : compactHeight);
        log.Visible = expanded;
        details.Text = expanded ? "Hide details" : "Show details";
        if (expanded && Bottom > work.Bottom && Top >= work.Top) Top = Math.Max(work.Top, work.Bottom - Height);
        Invalidate();
    }

    private async void StartInstallation(object sender, EventArgs args)
    {
        if (app != null) { await TryOpenMap(); return; }
        if (busy) return;
        busy = true;
        preflight = new CancellationTokenSource();
        var cancel = preflight;
        close.Text = "Cancel";
        install.Enabled = browse.Enabled = automatic.Enabled = false;
        progress.Visible = true;
        status.ForeColor = TextColor(Muted);
        status.Text = "Checking your Baldur’s Gate 3 installation…";
        tips.SetToolTip(status, null);
        log.Clear();
        string selectedFolder = gameData;
        bool canceled = false;
        try
        {
            app = await Task.Run(() => installer.Install(selectedFolder, (message, isDetail) =>
                BeginInvoke((Action)(() => WriteProgress(message, isDetail))),
                readiness => Invoke((Action)(() => ShowGameReadiness(readiness, cancel.Token))), cancel.Token));
        }
        catch (OperationCanceledException)
        {
            Result = 2;
            canceled = true;
        }
        catch (Exception error)
        {
            if (waitingForGame) RestoreInstallPanel();
            Result = 1;
            details.Visible = true;
            status.ForeColor = TextColor(Warning);
            status.Text = error.Message;
            tips.SetToolTip(status, error.Message);
            WriteProgress(error.Message, true);
            if (preflight == null) WriteProgress("Setup log: " + installer.LogPath, true);
            install.Text = "Retry setup";
            browse.Enabled = automatic.Enabled = true;
            if (TextRenderer.MeasureText(status.Text, status.Font, status.Size,
                TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl | TextFormatFlags.NoPrefix).Height > status.Height)
                SetDetails(true);
        }
        finally
        {
            preflight = null;
            cancel.Dispose();
            busy = progress.Visible = false;
            close.Text = "Close";
            install.Enabled = close.Enabled = true;
        }
        if (canceled) { Close(); return; }
        if (app == null) return;

        Result = 0;
        instruction.Text = "Installation complete";
        scope.Text = installer.ShortcutWarning ?? "Find Open Map and Share Screen in the Camp Atlas folder in your Start menu.";
        scope.ForeColor = TextColor(installer.ShortcutWarning == null ? Muted : Warning);
        tips.SetToolTip(scope, installer.ShortcutWarning);
        folderPanel.Visible = false;
        status.Text = String.Empty;
        tips.SetToolTip(status, null);
        install.Text = "Open Map";
        SetDetails(log.Visible);
        if (!options.NoOpen) await TryOpenMap(true);
    }

    private void ShowGameReadiness(GameReadiness readiness, CancellationToken cancellation)
    {
        // Once the setup enters the install transaction, finish it or let it roll back.
        if (cancellation.IsCancellationRequested) return;
        if (readiness == GameReadiness.Ready)
        {
            preflight = null;
            close.Text = "Close";
            close.Enabled = false;
            if (waitingForGame) RestoreInstallPanel();
            details.Visible = progress.Visible = true;
            status.Text = "Starting setup…";
            return;
        }

        bool firstWait = !waitingForGame;
        waitingForGame = true;
        folderPanel.Visible = install.Visible = details.Visible = progress.Visible = false;
        instruction.Text = readiness == GameReadiness.NeedsFirstLaunch
            ? "Open Baldur’s Gate 3 once"
            : "Finish your game session";
        scope.Text = AtlasInstaller.GameInstructions(readiness);
        status.Text = "Setup will continue automatically.";
        SetDetails(false);
        if (firstWait) close.Focus();
    }

    private void RestoreInstallPanel()
    {
        waitingForGame = false;
        instruction.Text = InstallationHeading;
        scope.Text = InstallationScope;
        folderPanel.Visible = install.Visible = true;
        SetDetails(false);
    }

    private void WriteProgress(string message, bool isDetail)
    {
        if (log.TextLength > 30000) log.Text = log.Text.Substring(log.TextLength - 20000);
        log.AppendText(message + Environment.NewLine);
        if (!isDetail) status.Text = message;
    }

    private async Task TryOpenMap(bool immediatelyAfterSetup = false)
    {
        busy = progress.Visible = true;
        install.Enabled = close.Enabled = false;
        status.ForeColor = TextColor(Muted);
        tips.SetToolTip(status, null);
        WriteProgress("Opening your campaign map…", false);
        try
        {
            await Task.Run(() => installer.OpenMap(app, immediatelyAfterSetup));
            Result = 0;
            status.ForeColor = TextColor(Green);
            WriteProgress("Your map is ready in your browser.", false);
        }
        catch (Exception error)
        {
            Result = 1;
            status.ForeColor = TextColor(Warning);
            status.Text = "Map launch needs attention. See the details below.";
            tips.SetToolTip(status, error.Message);
            SetDetails(true);
            WriteProgress(error.Message, true);
            log.SelectionStart = log.TextLength;
            log.ScrollToCaret();
        }
        finally
        {
            busy = progress.Visible = false;
            install.Enabled = close.Enabled = true;
        }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing && !IsDisposed)
        {
            logo.Image.Dispose();
            Icon.Dispose();
            tips.Dispose();
            grain.Dispose();
            headingFont.Dispose();
            titleFont.Dispose();
            emphasisFont.Dispose();
            bodyFont.Dispose();
        }
        base.Dispose(disposing);
    }
}
