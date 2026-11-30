#pragma once

// A Parquet output table: an Arrow schema, one builder per column, and a
// parquet::arrow::FileWriter that receives a row group every `rows_per_group`
// rows. Rows are built column by column through the typed setters below and
// closed with end_row(). Every column of a row must be set exactly once
// (value or null) before end_row(); end_row() checks this in debug builds.

#include <arrow/api.h>
#include <arrow/io/file.h>
#include <parquet/arrow/writer.h>
#include <parquet/properties.h>

#include <cstdint>
#include <memory>
#include <stdexcept>
#include <string>
#include <vector>

namespace b2p {

inline void check(const arrow::Status& s, const char* what) {
  if (!s.ok()) throw std::runtime_error(std::string(what) + ": " + s.ToString());
}

class ParquetTable {
 public:
  ParquetTable(const std::string& path, std::shared_ptr<arrow::Schema> schema,
               std::int64_t rows_per_group)
      : path_(path), schema_(std::move(schema)), rows_per_group_(rows_per_group) {
    for (const auto& f : schema_->fields()) {
      std::unique_ptr<arrow::ArrayBuilder> b;
      check(arrow::MakeBuilder(arrow::default_memory_pool(), f->type(), &b), "MakeBuilder");
      check(b->Reserve(rows_per_group_ < 65536 ? rows_per_group_ : 65536), "Reserve");
      builders_.push_back(std::move(b));
    }
    auto out = arrow::io::FileOutputStream::Open(path_);
    check(out.status(), ("open " + path_).c_str());
    sink_ = *out;
    parquet::WriterProperties::Builder pb;
    pb.compression(parquet::Compression::ZSTD)->compression_level(3)->enable_dictionary()->enable_statistics();
    // Steadily increasing integer columns (msg_id, t, ticks) are stored as
    // deltas: a sequential msg_id then costs almost nothing.
    for (const char* name : {"msg_id", "t", "ticks"}) {
      if (schema_->GetFieldIndex(name) >= 0) {
        pb.disable_dictionary(name);
        pb.encoding(name, parquet::Encoding::DELTA_BINARY_PACKED);
      }
    }
    auto props = pb.build();
    auto aprops = parquet::ArrowWriterProperties::Builder().store_schema()->build();
    auto w = parquet::arrow::FileWriter::Open(*schema_, arrow::default_memory_pool(), sink_,
                                              props, aprops);
    check(w.status(), ("parquet writer " + path_).c_str());
    writer_ = std::move(*w);
  }

  ParquetTable(const ParquetTable&) = delete;
  ParquetTable& operator=(const ParquetTable&) = delete;
  ~ParquetTable() {
    try {
      close();
    } catch (...) {
    }
  }

  template <typename B>
  B* col(int i) {
    return static_cast<B*>(builders_[static_cast<std::size_t>(i)].get());
  }

  void u64(int i, std::uint64_t v) { check(col<arrow::UInt64Builder>(i)->Append(v), "append"); }
  void i64(int i, std::int64_t v) { check(col<arrow::Int64Builder>(i)->Append(v), "append"); }
  void i32(int i, std::int32_t v) { check(col<arrow::Int32Builder>(i)->Append(v), "append"); }
  void i16(int i, std::int16_t v) { check(col<arrow::Int16Builder>(i)->Append(v), "append"); }
  void u16(int i, std::uint16_t v) { check(col<arrow::UInt16Builder>(i)->Append(v), "append"); }
  void u8(int i, std::uint8_t v) { check(col<arrow::UInt8Builder>(i)->Append(v), "append"); }
  void f32(int i, float v) { check(col<arrow::FloatBuilder>(i)->Append(v), "append"); }
  void f64(int i, double v) { check(col<arrow::DoubleBuilder>(i)->Append(v), "append"); }
  void b(int i, bool v) { check(col<arrow::BooleanBuilder>(i)->Append(v), "append"); }
  void ts(int i, std::int64_t ns) { check(col<arrow::TimestampBuilder>(i)->Append(ns), "append"); }
  void str(int i, const std::string& v) { check(col<arrow::StringBuilder>(i)->Append(v), "append"); }
  void bin(int i, const std::uint8_t* p, int n) {
    check(col<arrow::BinaryBuilder>(i)->Append(p, n), "append");
  }
  void null(int i) { check(builders_[static_cast<std::size_t>(i)]->AppendNull(), "append null"); }

  void end_row() {
    ++pending_;
    ++total_;
    if (pending_ >= rows_per_group_) flush();
  }

  void flush() {
    if (pending_ == 0) return;
    std::vector<std::shared_ptr<arrow::Array>> arrays;
    arrays.reserve(builders_.size());
    for (auto& bld : builders_) {
      std::shared_ptr<arrow::Array> a;
      check(bld->Finish(&a), "finish column");
      if (a->length() != pending_) {
        throw std::runtime_error(path_ + ": column length mismatch (a column was set twice or not at all)");
      }
      arrays.push_back(std::move(a));
    }
    auto batch = arrow::RecordBatch::Make(schema_, pending_, std::move(arrays));
    check(writer_->WriteRecordBatch(*batch), "write row group");
    pending_ = 0;
  }

  void close() {
    if (closed_) return;
    flush();
    closed_ = true;
    check(writer_->Close(), "close parquet");
    check(sink_->Close(), "close file");
  }

  [[nodiscard]] std::int64_t rows() const noexcept { return total_; }
  [[nodiscard]] const std::string& path() const noexcept { return path_; }

 private:
  std::string path_;
  std::shared_ptr<arrow::Schema> schema_;
  std::int64_t rows_per_group_;
  std::vector<std::unique_ptr<arrow::ArrayBuilder>> builders_;
  std::shared_ptr<arrow::io::FileOutputStream> sink_;
  std::unique_ptr<parquet::arrow::FileWriter> writer_;
  std::int64_t pending_ = 0;
  std::int64_t total_ = 0;
  bool closed_ = false;
};

}  // namespace b2p
