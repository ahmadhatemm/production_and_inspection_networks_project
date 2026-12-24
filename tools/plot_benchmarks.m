%% MCT 431 — Milestone 2 Benchmark Comparison Plotter (MATLAB R2025b)
% Author: Person 2 (Yousef)
% Reads a benchmark CSV exported from the Operator HMI ("Export Benchmark CSV")
% and generates a 3-panel comparison figure (Latency/Jitter, Throughput, Reliability).
%
% Usage in MATLAB R2025b:
%   plot_benchmarks('tools/sample_benchmark.csv')
%   plot_benchmarks('mct431_benchmark.csv', 'm2_benchmark_comparison_matlab.png')

function plot_benchmarks(csvFile, outFile)
    if nargin < 1 || strlength(string(csvFile)) == 0
        csvFile = fullfile('tools', 'sample_benchmark.csv');
    end
    if nargin < 2 || strlength(string(outFile)) == 0
        outFile = 'm2_benchmark_comparison_matlab.png';
    end

    T = readtable(csvFile, 'TextType', 'string');
    T.transport = upper(strtrim(T.transport));

    if ~ismember('retries', T.Properties.VariableNames)
        T.retries = zeros(height(T), 1);
    end
    if ~ismember('dropped', T.Properties.VariableNames)
        T.dropped = zeros(height(T), 1);
    end

    % Aggregate metrics by transport
    meanTbl = groupsummary(T, 'transport', 'mean', ...
        {'avg_latency_ms', 'max_latency_ms', 'jitter_ms', 'throughput_pps'});
    sumTbl = groupsummary(T, 'transport', 'sum', {'retries', 'dropped'});

    summaryTbl = join(meanTbl, sumTbl(:, {'transport', 'sum_retries', 'sum_dropped'}), 'Keys', 'transport');
    disp('=== MCT 431 Benchmark Summary ===');
    disp(summaryTbl);

    transports = categorical(summaryTbl.transport, summaryTbl.transport, 'Ordinal', true);

    fig = figure('Color', 'w', 'Position', [100, 100, 1280, 440]);
    tl = tiledlayout(fig, 1, 3, 'TileSpacing', 'compact', 'Padding', 'compact');
    title(tl, 'MCT 431 — Milestone 2 Transport Benchmark Comparison', ...
        'FontSize', 13, 'FontWeight', 'bold');

    % Panel 1: Latency & Jitter
    ax1 = nexttile(tl);
    latData = [summaryTbl.mean_avg_latency_ms, summaryTbl.mean_max_latency_ms, summaryTbl.mean_jitter_ms];
    b1 = bar(ax1, transports, latData);
    b1(1).FaceColor = [0.055, 0.647, 0.914];
    b1(2).FaceColor = [0.388, 0.400, 0.945];
    b1(3).FaceColor = [0.961, 0.620, 0.043];
    title(ax1, 'Latency & Jitter (Lower is Better)');
    ylabel(ax1, 'Time (ms)');
    legend(ax1, {'Avg Latency', 'Max Latency', 'Jitter'}, 'Location', 'northwest', 'Box', 'off');
    grid(ax1, 'on');

    % Panel 2: Throughput
    ax2 = nexttile(tl);
    b2 = bar(ax2, transports, summaryTbl.mean_throughput_pps);
    b2.FaceColor = [0.063, 0.725, 0.506];
    title(ax2, 'Throughput (Higher is Better)');
    ylabel(ax2, 'Parts / Second (pps)');
    grid(ax2, 'on');

    % Panel 3: Retries & Dropped
    ax3 = nexttile(tl);
    relData = [summaryTbl.sum_retries, summaryTbl.sum_dropped];
    b3 = bar(ax3, transports, relData);
    b3(1).FaceColor = [0.961, 0.620, 0.043];
    b3(2).FaceColor = [0.937, 0.267, 0.267];
    title(ax3, 'Total Retries & Dropped (Lower is Better)');
    ylabel(ax3, 'Count');
    legend(ax3, {'Retries', 'Dropped'}, 'Location', 'northwest', 'Box', 'off');
    grid(ax3, 'on');

    exportgraphics(fig, outFile, 'Resolution', 300);
    fprintf('Saved MATLAB chart to %s\n', outFile);
end
