import org.apache.flink.api.common.eventtime.WatermarkStrategy;
import org.apache.flink.api.common.restartstrategy.RestartStrategies;
import org.apache.flink.api.common.serialization.SimpleStringSchema;
import org.apache.flink.api.java.functions.KeySelector;
import org.apache.flink.configuration.Configuration;
import org.apache.flink.connector.kafka.source.KafkaSource;
import org.apache.flink.connector.kafka.source.enumerator.initializer.OffsetsInitializer;
import org.apache.flink.streaming.api.datastream.DataStream;
import org.apache.flink.streaming.api.datastream.SingleOutputStreamOperator;
import org.apache.flink.streaming.api.environment.StreamExecutionEnvironment;
import org.apache.flink.streaming.api.functions.sink.RichSinkFunction;
import org.apache.flink.streaming.api.functions.sink.SinkFunction;
import org.apache.flink.streaming.api.functions.windowing.ProcessWindowFunction;
import org.apache.flink.streaming.api.windowing.assigners.TumblingEventTimeWindows;
import org.apache.flink.streaming.api.windowing.time.Time;
import org.apache.flink.streaming.api.windowing.windows.TimeWindow;
import org.apache.flink.util.Collector;
import org.apache.flink.util.OutputTag;

import java.io.BufferedWriter;
import java.io.File;
import java.io.FileWriter;
import java.io.PrintWriter;
import java.time.Duration;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Meta-Lens 迟到事件侧输出作业。
 *
 * 与主 Flink SQL 作业消费同一个 Kafka 主题、使用相同的 5 秒 out-of-orderness 水位与
 * 1 分钟滚动事件时间窗口；窗口关闭后到达的事件会被 Flink 的 WindowOperator 放入
 * sideOutputLateData 侧输出，并由本作业追加写入本地 JSONL 文件，供流批对账脚本核对。
 *
 * 提交：
 *   flink run -d -c LateEventSideOutputJob build/late-event-side-output.jar \
 *     --bootstrap 127.0.0.1:9092 --topic meta_lens_events --out data/stream/late_events.jsonl
 */
public class LateEventSideOutputJob {

    private static final Pattern EVENT_TIME = Pattern.compile("\"event_time\"\\s*:\\s*(\\d+)");

    private static long extractEventTime(String line) {
        Matcher m = EVENT_TIME.matcher(line);
        if (!m.find()) {
            return -1L;
        }
        try {
            return Long.parseLong(m.group(1));
        } catch (NumberFormatException exc) {
            return -1L;
        }
    }

    public static void main(String[] args) throws Exception {
        String bootstrap = "127.0.0.1:9092";
        String topic = "meta_lens_events";
        String outPath = "data/stream/late_events.jsonl";
        String groupId = "meta_lens_late_detector";
        for (int i = 0; i + 1 < args.length; i++) {
            switch (args[i]) {
                case "--bootstrap":
                    bootstrap = args[i + 1];
                    break;
                case "--topic":
                    topic = args[i + 1];
                    break;
                case "--out":
                    outPath = args[i + 1];
                    break;
                case "--group":
                    groupId = args[i + 1];
                    break;
                default:
                    break;
            }
        }

        StreamExecutionEnvironment env = StreamExecutionEnvironment.getExecutionEnvironment();
        env.setParallelism(1);
        env.enableCheckpointing(10_000L);
        // 与 SQL 作业一致：缩短周期性 watermark 发射间隔，降低水位相对记录的滞后
        env.getConfig().setAutoWatermarkInterval(50L);
        env.setRestartStrategy(RestartStrategies.fixedDelayRestart(100, org.apache.flink.api.common.time.Time.seconds(2)));

        KafkaSource<String> source = KafkaSource.<String>builder()
                .setBootstrapServers(bootstrap)
                .setTopics(topic)
                .setGroupId(groupId)
                .setStartingOffsets(OffsetsInitializer.earliest())
                .setValueOnlyDeserializer(new SimpleStringSchema())
                .build();

        WatermarkStrategy<String> watermark = WatermarkStrategy
                .<String>forBoundedOutOfOrderness(Duration.ofSeconds(5))
                .withTimestampAssigner((event, recordTimestamp) -> extractEventTime(event));

        DataStream<String> events = env
                .fromSource(source, WatermarkStrategy.noWatermarks(), "kafka-events")
                .filter(LateEventSideOutputJob::isValidEvent)
                .assignTimestampsAndWatermarks(watermark);

        final OutputTag<String> lateTag = new OutputTag<String>("late-events") {
        };

        SingleOutputStreamOperator<String> windowed = events
                .keyBy(new KeySelector<String, String>() {
                    @Override
                    public String getKey(String value) {
                        return "all";
                    }
                })
                .window(TumblingEventTimeWindows.of(Time.minutes(1)))
                .sideOutputLateData(lateTag)
                .process(new ProcessWindowFunction<String, String, String, TimeWindow>() {
                    @Override
                    public void process(String key, Context context, Iterable<String> elements,
                                        Collector<String> out) {
                        // 主聚合由 Flink SQL 作业写入 Paimon；本作业只收集迟到侧输出。
                    }
                });

        DataStream<String> lateEvents = windowed.getSideOutput(lateTag);
        lateEvents.addSink(new LateFileSink(outPath)).name("late-file-sink").setParallelism(1);

        env.execute("meta-lens-late-side-output");
    }

    private static boolean isValidEvent(String line) {
        // 水位哨兵必须保留：它负责推进 watermark，让后续到达的旧事件真正变成迟到事件。
        return extractEventTime(line) > 0;
    }

    public static class LateFileSink extends RichSinkFunction<String> {
        private final String path;
        private transient PrintWriter writer;

        public LateFileSink(String path) {
            this.path = path;
        }

        @Override
        public void open(Configuration parameters) throws Exception {
            File file = new File(path);
            File parent = file.getParentFile();
            if (parent != null) {
                parent.mkdirs();
            }
            writer = new PrintWriter(new BufferedWriter(new FileWriter(file, true)));
        }

        @Override
        public void invoke(String value, SinkFunction.Context context) throws Exception {
            writer.println(value);
            writer.flush();
        }

        @Override
        public void close() throws Exception {
            if (writer != null) {
                writer.flush();
                writer.close();
                writer = null;
            }
        }
    }
}
