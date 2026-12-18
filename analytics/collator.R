# Collator's R helper: base R only, no packages needed.
#
#   source(file.path(Sys.getenv("COLLATOR_HELPER", "analytics"), "collator.R"))   # or the path you were given
#   data <- collator_read()                       # the analysis folder named by COLLATOR_ANALYSIS_DIR
#   unit <- collator_unit_check(data, "reading")  # stops if a value mixes units or has no declared unit
#   model_data <- collator_complete(data, c("reading", "listener"))   # says what it leaves out
#   collator_write_result(collator_result(outcome = "reading", contrast = "B - A", estimate = 0.12,
#                                         unit = unit, n = nrow(model_data),
#                                         exclusions = attr(model_data, "collator_n_excluded"),
#                                         analysis_label = "exploratory"))
#   collator_session()
#
# Nothing here aggregates, drops, or fills in a value, and nothing writes over a file. Run it through
# `collator analytics run`, which sets COLLATOR_ANALYSIS_DIR, COLLATOR_RESULTS, and COLLATOR_SESSION.

.collator_result_columns <- c("outcome", "contrast", "estimate", "unit", "lower", "upper", "interval_level",
                              "interval_method", "n", "exclusions", "model", "converged", "fallback",
                              "multiplicity", "analysis_label", "seed", "draws_attempted", "draws_valid")

.collator_csv <- function(path, ...) {
  utils::read.csv(path, colClasses = "character", na.strings = "", stringsAsFactors = FALSE,
                  check.names = FALSE, fileEncoding = "UTF-8", ...)
}

# Reads an analysis folder written by `collator analytics export`. Every row is kept, with its id in
# collator_row_id. Decimal and date fields become numbers and dates; the field's own text is kept on
# the column as attr(, "collator_raw"), and its canonical decimal text as attr(, "collator_decimal").
# A cell that is empty stays NA, and a cell that was not readable as a decimal or a date warns.
# convert = FALSE returns every column as text, with the __decimal and __date columns beside them.
# Conversion to R numeric uses double precision. Keep exact accounting sums and reconciliation in Collator;
# the raw and canonical attributes preserve the exported digits but do not make R arithmetic exact.
collator_read <- function(dir = Sys.getenv("COLLATOR_ANALYSIS_DIR"), convert = TRUE) {
  if (!nzchar(dir) || !dir.exists(dir)) stop("Give the analysis folder, or run through `collator analytics run --analysis`.")
  need <- file.path(dir, c("data.csv", "columns.csv", "provenance.csv", "issues.csv"))
  if (!all(file.exists(need))) stop("This is not an analysis folder: ", paste(basename(need)[!file.exists(need)], collapse = ", "), " is missing.")
  columns <- .collator_csv(file.path(dir, "columns.csv"))
  prov <- utils::read.csv(file.path(dir, "provenance.csv"), colClasses = "character", na.strings = character(0),
                          stringsAsFactors = FALSE, fileEncoding = "UTF-8")
  provenance <- stats::setNames(as.list(prov$value), prov$key)
  if (!identical(provenance$format, "collator analysis 1")) stop("Not a format this helper reads: ", provenance$format)
  data <- .collator_csv(file.path(dir, "data.csv"))
  if (!identical(names(data), columns$name)) stop("data.csv and columns.csv disagree about the columns.")
  if (nrow(data) != as.integer(provenance$exported)) stop("data.csv holds ", nrow(data), " rows; the export wrote ", provenance$exported, ".")
  if (exists("sha256sum", envir = asNamespace("tools"), inherits = FALSE) && !is.null(provenance$data_sha256)) {
    if (!identical(unname(tools::sha256sum(file.path(dir, "data.csv"))), provenance$data_sha256)) stop("data.csv changed since it was exported.")
  } else if (!is.null(provenance$data_sha256)) {
    message("collator_read: tools::sha256sum is unavailable here; run `collator analytics verify` for the full fingerprint check.")
  }
  invalid <- columns[!is.na(columns$n_invalid) & as.integer(columns$n_invalid) > 0, , drop = FALSE]
  if (nrow(invalid)) {
    detail <- paste0(invalid$name, " (", invalid$n_invalid, ")", collapse = ", ")
    if (convert) {
      warning("Cells that are not readable as their field's type are NA (the text is kept in collator_raw): ",
              detail, call. = FALSE)
    } else {
      warning("Cells that are not readable as their field's type have empty canonical decimal/date cells; ",
              "the original field text is unchanged and no conversion attributes are added: ", detail, call. = FALSE)
    }
  }
  if (convert) {
    for (i in which(columns$role %in% c("decimal", "date"))) {
      name <- columns$name[i]
      field <- columns$field[i]
      value <- if (columns$role[i] == "decimal") as.numeric(data[[name]]) else as.Date(data[[name]], format = "%Y-%m-%d")
      if (columns$role[i] == "decimal") {
        mantissa <- sub("[eE].*$", "", data[[name]])
        digits <- sub("^0+", "", gsub("[^0-9]", "", mantissa))
        if (any(nchar(digits) > 15, na.rm = TRUE)) {
          warning("collator_read: a decimal has more than 15 significant digits; R numeric conversion can lose digits. Use Collator for exact sums.", call. = FALSE)
        }
      }
      attr(value, "collator_raw") <- data[[field]]
      attr(value, "collator_decimal") <- if (columns$role[i] == "decimal") data[[name]] else NULL
      attr(value, "collator_field") <- field
      data[[field]] <- value
      data[[name]] <- NULL
    }
  }
  if (convert && any(columns$role == "decimal")) {
    message("collator_read: R numeric conversion is for statistics, not exact accounting; reconciliation was not run. Raw and canonical text are retained on each decimal column.")
  }
  issues <- .collator_csv(file.path(dir, "issues.csv"))
  attr(data, "collator") <- list(dir = normalizePath(dir), provenance = provenance, columns = columns, issues = issues,
                                 converted = convert)
  if (nrow(issues)) message("collator_read: ", nrow(issues), " row(s) could not be placed in data.csv; see attr(data, 'collator')$issues.")
  if (!identical(provenance$withheld, "0")) message("collator_read: ", provenance$withheld, " row(s) were withheld by fences and are not in this data.")
  data
}

collator_provenance <- function(data) attr(data, "collator")$provenance

# The one unit of a value column, from the unit field the package declares for it (or unit_col).
# Stops if there is no declared unit field, a unit is missing, or the units differ: values in different
# units are never analyzed together here. Convert on purpose, or analyze each unit alone.
collator_unit_check <- function(data, value, unit_col = NULL) {
  meta <- attr(data, "collator")
  if (is.null(meta)) stop("This data was not read with collator_read().")
  if (!value %in% names(data)) stop(value, " is not a column.")
  if (is.null(unit_col)) {
    declared <- meta$columns$unit_field[meta$columns$field %in% value & !is.na(meta$columns$unit_field)]
    declared <- unique(unlist(strsplit(declared, "; ", fixed = TRUE)))
    if (length(declared) != 1) stop("The package declares no single unit field for ", value, ". Name one with unit_col.")
    unit_col <- declared
  }
  if (!unit_col %in% names(data)) stop("The unit column ", unit_col, " is not in the data.")
  if (nrow(data) == 0) stop("No rows in data; cannot check units in ", unit_col, ".")
  units <- data[[unit_col]]
  if (anyNA(units) || any(!nzchar(trimws(as.character(units))))) {
    stop(sum(is.na(units) | !nzchar(trimws(as.character(units)))), " row(s) have no unit in ", unit_col, ".")
  }
  found <- unique(as.character(units))
  if (length(found) > 1) stop("Mixed units in ", unit_col, ": ", paste(found, collapse = ", "), ".")
  if (length(found) != 1) stop("No unit found in ", unit_col, ".")
  found
}

# The rows with no missing value in vars. It says how many it left out, and which: the excluded ids are
# attr(, "collator_excluded"), and the count attr(, "collator_n_excluded"). Use it instead of na.omit.
collator_complete <- function(data, vars) {
  absent <- setdiff(vars, names(data))
  if (length(absent)) stop("Not columns of the data: ", paste(absent, collapse = ", "))
  keep <- rep(TRUE, nrow(data))
  for (v in vars) keep <- keep & !is.na(data[[v]]) & nzchar(trimws(as.character(data[[v]])))
  out <- data[keep, , drop = FALSE]
  gone <- data[!keep, , drop = FALSE]
  attr(out, "collator") <- attr(data, "collator")
  attr(out, "collator_excluded") <- if ("collator_row_id" %in% names(gone)) gone$collator_row_id else character(0)
  attr(out, "collator_n_excluded") <- sum(!keep)
  by <- vapply(vars, function(v) {
    missing <- is.na(data[[v]]) | !nzchar(trimws(as.character(data[[v]])))
    sum(missing)
  }, numeric(1))
  message("collator_complete: kept ", sum(keep), " of ", nrow(data), " rows; ", sum(!keep),
          " left out for a missing value (", paste0(vars, " ", by, collapse = ", "), ").")
  out
}

.collator_count <- function(x) {
  if (length(x) == 0) return(x)
  if (all(is.na(x)) && !(is.numeric(x) && any(is.nan(x)))) return(x)
  if (!is.numeric(x) || any(is.nan(x))) stop("A count is a whole number.")
  keep <- !is.na(x)
  vals <- x[keep]
  if (any(!is.finite(vals) | vals != floor(vals))) stop("A count is a whole number.")
  out <- rep(NA_character_, length(x))
  out[keep] <- vapply(vals, function(v) format(v, scientific = FALSE, trim = TRUE), character(1))
  out
}

# One row of the result contract. Every field is optional; extras (name = value) are kept as columns.
collator_result <- function(outcome = NA, contrast = NA, estimate = NA, unit = NA, lower = NA, upper = NA,
                            interval_level = NA, interval_method = NA, n = NA, exclusions = NA, model = NA,
                            converged = NA, fallback = NA, multiplicity = NA, analysis_label = NA, seed = NA,
                            draws_attempted = NA, draws_valid = NA, ...) {
  if (any(!is.na(analysis_label) & !(analysis_label %in% c("prespecified", "exploratory")))) {
    stop("analysis_label is \"prespecified\" or \"exploratory\".")
  }
  if (any(!is.na(interval_level))) {
    if (!is.numeric(interval_level) || any(!is.na(interval_level) & (!is.finite(interval_level) | !(interval_level > 0 & interval_level < 1)))) {
      stop("interval_level is a proportion, such as 0.95.")
    }
  }
  if (any(!is.na(estimate) & is.na(unit))) warning("An estimate with no unit.", call. = FALSE)
  n <- .collator_count(n)
  exclusions <- .collator_count(exclusions)
  seed <- .collator_count(seed)
  draws_attempted <- .collator_count(draws_attempted)
  draws_valid <- .collator_count(draws_valid)
  row <- data.frame(outcome = outcome, contrast = contrast, estimate = estimate, unit = unit, lower = lower,
                    upper = upper, interval_level = interval_level, interval_method = interval_method, n = n,
                    exclusions = exclusions, model = model, converged = converged, fallback = fallback,
                    multiplicity = multiplicity, analysis_label = analysis_label, seed = seed,
                    draws_attempted = draws_attempted, draws_valid = draws_valid, stringsAsFactors = FALSE)
  extra <- list(...)
  if (length(extra)) {
    if (is.null(names(extra)) || any(!nzchar(names(extra))) || any(names(extra) %in% .collator_result_columns)) {
      stop("Name each extra column, and not as one of the contract's columns.")
    }
    row <- cbind(row, as.data.frame(extra, stringsAsFactors = FALSE))
  }
  row
}

.collator_new_file <- function(path, write) {
  if (!nzchar(path)) stop("No path: run through `collator analytics run`, or give one.")
  if (file.exists(path)) stop(path, " exists. Choose a new name; this writes over nothing.")
  tmp <- tempfile(pattern = ".collator-", tmpdir = dirname(path))
  on.exit(unlink(tmp), add = TRUE)
  write(tmp)
  if (!suppressWarnings(file.link(tmp, path))) {
    stop(path, " exists, or this filesystem cannot make a new hard link safely. Choose a new name.")
  }
  invisible(path)
}

# Writes a data frame (one or more rows from collator_result, or anything) as a new CSV, atomically.
collator_write_result <- function(x, path = Sys.getenv("COLLATOR_RESULTS")) {
  .collator_new_file(path, function(tmp) utils::write.csv(x, tmp, row.names = FALSE, na = "NA", fileEncoding = "UTF-8"))
}

# Writes the R version, platform, RNG, libraries, and attached packages as a new text file (to the screen
# when no path is given). It records no environment variables.
collator_session <- function(path = Sys.getenv("COLLATOR_SESSION")) {
  lines <- c(paste("written:", format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z")), R.version.string,
             paste("platform:", R.version$platform),
             paste("RNGkind:", paste(RNGkind(), collapse = ", ")),
             paste("libPaths:", paste(.libPaths(), collapse = ";")),
             paste("locale:", Sys.getlocale()), "", utils::capture.output(print(utils::sessionInfo())))
  if (!nzchar(path)) {
    writeLines(lines)
    return(invisible(NULL))
  }
  .collator_new_file(path, function(tmp) writeLines(lines, tmp, useBytes = FALSE))
}
